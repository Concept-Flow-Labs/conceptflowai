"""Authenticated delivery commands; exact content is rendered before review."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Engine

from conceptflowai.config import Settings
from conceptflowai.db import transaction, verify_runtime_role
from conceptflowai.delivery.configuration import DeliveryProviderPolicy
from conceptflowai.delivery.domain import (
    TEMPLATE_VERSION,
    DeliveryServiceError,
    PrepareDeliveryRequest,
    StandingAuthorizationRequest,
    normalize_mailbox,
    notice_template,
    report_notice,
)
from conceptflowai.delivery.repository import DeliveryContext, DeliveryLimits, DeliverySender
from conceptflowai.runtime.repository import RunRepository
from conceptflowai.tenancy.models import User
from conceptflowai.tenancy.repository import TenancyRepository
from conceptflowai.workflows.documents import canonical_hash
from conceptflowai.workflows.repository import WorkflowRepository

if TYPE_CHECKING:
    from conceptflowai.delivery.repository import (
        DeliveryEffectRecord,
        DeliveryRepository,
        StandingAuthorizationRecord,
    )


def sender_for_policy(policy: DeliveryProviderPolicy, app_origin: str) -> DeliverySender:
    return DeliverySender(
        policy.id,
        canonical_hash(
            {
                "sender": policy.sender_identity_hash,
                "app_origin": app_origin.rstrip("/"),
                "template": TEMPLATE_VERSION,
            }
        ),
        policy.sender,
        TEMPLATE_VERSION,
    )


class DeliveryService:
    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.settings, self.engine = settings, engine

    @property
    def repository(self) -> DeliveryRepository:
        from conceptflowai.delivery.repository import DeliveryRepository

        return DeliveryRepository(self.engine)

    def setup(self, user_id: UUID, workspace_id: UUID) -> dict[str, Any]:
        if TenancyRepository(self.engine).get_workspace(user_id, workspace_id) is None:
            raise DeliveryServiceError("DELIVERY_NOT_FOUND", "Workspace not found.", 404)
        verify_runtime_role(self.engine)
        with transaction(self.engine, user_id, workspace_id) as session:
            user = session.get(User, user_id)
            recipient = None
            if user and user.active and user.email_verified and user.email:
                with suppress(ValueError):
                    recipient = normalize_mailbox(user.email)
        profiles = [
            {
                "id": policy.id,
                "label": policy.label,
                "profile": policy.profile.value,
                "sender": policy.sender,
                "sender_identity_hash": sender_for_policy(
                    policy, self.settings.app_public_origin
                ).identity_hash,
                "policy_version": policy.policy_version,
                "template_version": TEMPLATE_VERSION,
                "available": self.settings.delivery_enabled
                and policy.sender_verified
                and recipient is not None,
                "reason_code": None if policy.sender_verified else "DELIVERY_SENDER_UNVERIFIED",
            }
            for policy in self.settings.delivery_providers
        ]
        reason = None
        if not self.settings.delivery_enabled:
            reason = "DELIVERY_DISABLED"
        elif not profiles:
            reason = "DELIVERY_NOT_CONFIGURED"
        elif recipient is None:
            reason = "DELIVERY_RECIPIENT_UNVERIFIED"
        elif not any(profile["available"] for profile in profiles):
            reason = "DELIVERY_SENDER_UNVERIFIED"
        return {
            "enabled": reason is None,
            "reason_code": reason,
            "verified_recipient": recipient,
            "template": notice_template(self.settings.app_public_origin),
            "providers": profiles,
        }

    def policy(self, identifier: str) -> DeliveryProviderPolicy:
        for policy in self.settings.delivery_policies():
            if policy.id == identifier and policy.sender_verified:
                return policy
        raise DeliveryServiceError(
            "DELIVERY_PROVIDER_UNAVAILABLE",
            "Configure and verify an approved sender first.",
            409,
        )

    def prepare(
        self, user_id: UUID, run_id: UUID, request: PrepareDeliveryRequest, key: str
    ) -> DeliveryEffectRecord:
        run = RunRepository(self.engine).get(user_id, run_id)
        command_hash = canonical_hash(request.model_dump(mode="json"))
        replay = self.repository.replay(user_id, run.workspace_id, key, command_hash)
        if replay is not None:
            return replay
        policy = self.policy(request.provider_id)
        sender = sender_for_policy(policy, self.settings.app_public_origin)

        def render(context: DeliveryContext) -> dict[str, Any]:
            payload = report_notice(
                effect_id=context.effect_id,
                run_id=context.run_id,
                workflow_name="Your workflow",
                sender=context.sender.sender,
                recipient=context.recipient,
                app_origin=self.settings.app_public_origin,
                created_at=context.created_at,
            )
            # Trace metadata is minted by the ledger before content is approved.
            payload["message_id"] = context.message_id
            return payload

        return self.repository.prepare(
            user_id,
            run_id,
            key,
            command_hash,
            sender,
            render,
            DeliveryLimits(
                daily_sends=self.settings.delivery_daily_actor_limit,
                workspace_daily_sends=self.settings.delivery_daily_workspace_limit,
                max_pending=10,
                max_attempts=self.settings.delivery_max_attempts,
                approval_seconds=self.settings.delivery_approval_ttl_seconds,
                effect_seconds=self.settings.delivery_lifetime_seconds,
                attempt_timeout_seconds=self.settings.delivery_timeout_seconds,
            ),
            artifact_id=request.artifact_id,
            standing_id=request.standing_authorization_id,
        )

    def list_for_run(self, user_id: UUID, run_id: UUID) -> list[DeliveryEffectRecord]:
        run = RunRepository(self.engine).get(user_id, run_id)
        return self.repository.list_effects(user_id, run.workspace_id, run_id=run_id)

    def list_standing_for_workflow(
        self,
        user_id: UUID,
        workflow_id: UUID,
    ) -> list[StandingAuthorizationRecord]:
        workflow, _ = WorkflowRepository(self.engine).get(user_id, workflow_id)
        return self.repository.list_standing(
            user_id, workflow.workspace_id, workflow_id=workflow_id
        )

    def create_standing(
        self, user_id: UUID, workflow_id: UUID, request: StandingAuthorizationRequest, key: str
    ) -> StandingAuthorizationRecord:
        workflow, _ = WorkflowRepository(self.engine).get(user_id, workflow_id)
        policy = self.policy(request.provider_id)
        if request.daily_limit > self.settings.delivery_daily_actor_limit:
            raise DeliveryServiceError(
                "DELIVERY_LIMIT_INVALID", "Use a daily limit within your allowance."
            )
        return self.repository.create_standing(
            user_id,
            workflow.workspace_id,
            workflow_id,
            request.revision,
            sender_for_policy(policy, self.settings.app_public_origin),
            key,
            canonical_hash(request.model_dump(mode="json")),
            daily_limit=request.daily_limit,
            expires_at=datetime.now(UTC) + timedelta(days=request.expires_in_days),
            max_uses=request.max_uses,
            expected_execution_hash=request.execution_hash,
        )
