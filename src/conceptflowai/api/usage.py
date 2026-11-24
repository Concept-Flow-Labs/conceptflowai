"""Private read-only projection of the allowances enforced by each authority."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import Engine, func, select
from starlette.concurrency import run_in_threadpool

from conceptflowai.api.errors import APIError
from conceptflowai.api.security import SessionSecurity
from conceptflowai.artifacts.models import Artifact
from conceptflowai.auth.models import Principal
from conceptflowai.config import Settings
from conceptflowai.connections.models import ConnectionRequestWindow, ConnectionWorkspaceCapacity
from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.delivery.models import DeliveryQuotaWindow, DeliveryWorkspaceQuotaWindow
from conceptflowai.operations.lifecycle import workspace_active
from conceptflowai.planning.models import PlanningBudgetWindow
from conceptflowai.runtime.models import RuntimeWorkspaceCapacity
from conceptflowai.tenancy.models import Membership, User


class UsageMetric(BaseModel):
    id: str
    label: str
    unit: Literal["runs", "tokens", "microusd", "notices", "bytes", "requests", "imports"]
    scope: Literal["workspace", "actor"]
    limit: int | None
    reserved: int
    settled: int
    remaining: int | None
    enforced: bool
    known: bool
    enabled: bool
    note: str


class UsageLimits(BaseModel):
    upload_max_bytes: int
    table_max_rows: int
    run_artifact_max_bytes: int
    run_active_timeout_seconds: int


class UsageView(BaseModel):
    workspace_id: UUID
    generated_at: datetime
    period_start: datetime
    period_end: datetime
    blocked: bool
    metrics: list[UsageMetric]
    limits: UsageLimits


def usage_view(engine: Engine, settings: Settings, user_id: UUID, workspace_id: UUID) -> UsageView:
    verify_runtime_role(engine)
    with transaction(engine, user_id, workspace_id) as session:
        if not workspace_active(session, workspace_id, lock=True):
            raise APIError(404, "WORKSPACE_NOT_FOUND", "Workspace not found.")
        role = session.scalar(
            select(Membership.role)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.workspace_id == workspace_id,
                Membership.user_id == user_id,
                User.active.is_(True),
            )
        )
        if role is None:
            raise APIError(404, "WORKSPACE_NOT_FOUND", "Workspace not found.")
        if role not in {"owner", "admin", "builder"}:
            raise APIError(403, "USAGE_FORBIDDEN", "Usage requires builder access.")
        now = session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)
        now = now.astimezone(UTC)
        day = now.date()
        start = datetime.combine(day, datetime.min.time(), UTC)
        capacity = session.get(RuntimeWorkspaceCapacity, workspace_id)
        planning = session.get(PlanningBudgetWindow, (workspace_id, day))
        delivery = session.get(DeliveryWorkspaceQuotaWindow, (workspace_id, day))
        actor_delivery = session.get(DeliveryQuotaWindow, (workspace_id, user_id, day))
        blocked = (
            session.scalar(
                select(PlanningBudgetWindow.workspace_id)
                .where(
                    PlanningBudgetWindow.workspace_id == workspace_id,
                    PlanningBudgetWindow.blocked.is_(True),
                )
                .limit(1)
            )
            is not None
        )
        storage_bytes = session.scalar(
            select(func.coalesce(func.sum(Artifact.verified_size_bytes), 0)).where(
                Artifact.workspace_id == workspace_id,
                Artifact.owner_user_id == user_id,
                Artifact.state == "READY",
                Artifact.expires_at > now,
            )
        )
        metrics: list[UsageMetric] = []

        def metric(
            identifier: str,
            label: str,
            unit: Literal["runs", "tokens", "microusd", "notices", "bytes", "requests", "imports"],
            scope: Literal["workspace", "actor"],
            limit: int | None,
            reserved: int,
            settled: int,
            enabled: bool,
            note: str,
            *,
            known: bool = True,
        ) -> None:
            metrics.append(
                UsageMetric(
                    id=identifier,
                    label=label,
                    unit=unit,
                    scope=scope,
                    limit=limit,
                    reserved=reserved,
                    settled=settled,
                    remaining=max(0, limit - reserved - settled) if limit is not None else None,
                    enforced=limit is not None,
                    known=known,
                    enabled=enabled,
                    note=note,
                )
            )

        metric(
            "active_runs",
            "Active runs",
            "runs",
            "workspace",
            settings.runtime_max_active_runs,
            capacity.active_runs if capacity else 0,
            0,
            bool(
                settings.python_nodes_enabled
                or settings.connectors_enabled
                or settings.ai_node_model
            ),
            "Current concurrency, shared by manual and scheduled runs; released at terminal state.",
        )
        metric(
            "planning_tokens",
            "AI planning tokens",
            "tokens",
            "workspace",
            planning.token_limit if planning else settings.planning_daily_tokens,
            planning.reserved_tokens if planning else 0,
            planning.charged_tokens if planning else 0,
            settings.planning_enabled,
            "UTC-day allowance. Unknown or provisional usage keeps its conservative charge.",
        )
        cost_known = not planning or planning.unknown_cost_attempts == 0
        if planning and planning.reserved_tokens:
            cost_known = cost_known and not any(
                model.input_microusd_per_million is None
                for provider in settings.provider_policies()
                for model in provider.models
            )
        metric(
            "planning_cost",
            "AI planning cost",
            "microusd",
            "workspace",
            planning.cost_limit_microusd if planning else settings.planning_daily_cost_microusd,
            planning.reserved_cost_microusd if planning else 0,
            planning.charged_cost_microusd if planning else 0,
            settings.planning_enabled,
            "Configured accounting rates, not a provider invoice. "
            "Unpriced usage is unknown, not zero.",
            known=cost_known,
        )
        for identifier, label, scope, window, limit in (
            (
                "delivery_workspace",
                "Report notices",
                "workspace",
                delivery,
                settings.delivery_daily_workspace_limit,
            ),
            (
                "delivery_actor",
                "Your report notices",
                "actor",
                actor_delivery,
                settings.delivery_daily_actor_limit,
            ),
        ):
            metric(
                identifier,
                label,
                "notices",
                cast(Literal["workspace", "actor"], scope),
                window.daily_limit if window else limit,
                window.reserved if window else 0,
                window.accepted + window.indeterminate if window else 0,
                settings.delivery_enabled,
                "Accepted and indeterminate submissions retain allowance; "
                "acceptance does not prove inbox delivery.",
            )
        metric(
            "private_storage",
            "Your retained files",
            "bytes",
            "actor",
            None,
            0,
            int(storage_bytes or 0),
            settings.artifacts_enabled,
            "Observed READY unexpired file bytes visible to you. "
            "No aggregate storage allowance is configured.",
        )
        connection_capacity = session.get(ConnectionWorkspaceCapacity, workspace_id)
        metric(
            "active_imports",
            "Active source imports",
            "imports",
            "workspace",
            settings.connection_max_active_imports,
            connection_capacity.active_imports if connection_capacity else 0,
            0,
            settings.connections_enabled,
            "Concurrent imports retain capacity while files await scanning and enrollment.",
        )
        windows = {
            source_window.policy_id: source_window
            for source_window in session.scalars(
                select(ConnectionRequestWindow).where(
                    ConnectionRequestWindow.workspace_id == workspace_id,
                    ConnectionRequestWindow.day == day,
                )
            )
        }
        policies = {
            policy.id: policy
            for policy in settings.connection_providers
            if policy.workspace_id == workspace_id and policy.owner_user_id == user_id
        }
        for policy_id in sorted(set(windows) | set(policies)):
            source_window, policy = windows.get(policy_id), policies.get(policy_id)
            source_limit = (
                source_window.daily_limit
                if source_window
                else policy.daily_request_limit
                if policy
                else None
            )
            if source_limit is not None and policy is not None:
                source_limit = min(source_limit, policy.daily_request_limit)
            metric(
                "source_requests:" + policy_id,
                "Source allowance: " + policy_id,
                "requests",
                "actor",
                source_limit,
                source_window.reserved_requests if source_window else 0,
                source_window.charged_unknown_requests if source_window else 0,
                settings.connections_enabled and policy is not None,
                "Conservative IMAP command allowance charged at first dispatch in UTC. "
                "Unknown outcomes keep the full bounded charge; "
                "this is not measured provider usage.",
            )
        return UsageView(
            workspace_id=workspace_id,
            generated_at=now,
            period_start=start,
            period_end=start + timedelta(days=1),
            blocked=blocked,
            metrics=metrics,
            limits=UsageLimits(
                **{name: getattr(settings, name) for name in UsageLimits.model_fields}
            ),
        )


def usage_router(engine: Engine, settings: Settings, security: SessionSecurity) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["usage"])

    @router.get("/workspaces/{workspace_id}/usage", response_model=UsageView)
    async def get_usage(
        workspace_id: UUID,
        actor: Annotated[Principal, Depends(security.current_principal)],
    ) -> UsageView:
        return await run_in_threadpool(usage_view, engine, settings, actor.user_id, workspace_id)

    return router
