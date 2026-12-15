"""Separate bounded planning worker; no workflow, artifact or connector writes."""

from __future__ import annotations

import argparse
import signal
import threading
import time
from collections.abc import Callable
from uuid import UUID, uuid4

from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.config import PlanningWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.planning.branching import (
    AUTHORING_VERSIONS,
    GRAPH_PURPOSES,
    branching_catalog,
    branching_request,
    compile_branching_candidate,
    graph_prompt,
)
from conceptflowai.planning.configuration import ModelPolicy, ProviderPolicy
from conceptflowai.planning.domain import (
    PlanningCompileError,
    model_output_schema,
)
from conceptflowai.planning.environment import API_CREDENTIAL_MARKER
from conceptflowai.planning.functions import (
    BATCH_GUIDED_FUNCTION_VERSIONS,
    FUNCTION_REVIEW_VERSIONS,
    REQUIREMENTS_PROMPT_VERSION,
    captured_function,
    compile_function_candidate,
    function_prompt_hash,
    function_request,
    function_version,
    is_function_job,
    partial_function_source,
)
from conceptflowai.planning.prompts import catalog_snapshot
from conceptflowai.planning.provider_types import PlanningProvider, ProviderError, Usage
from conceptflowai.planning.repository import PlanningClaim, PlanningJobs, PlanningUsage
from conceptflowai.planning.service import policy_hash
from conceptflowai.workflows.documents import canonical_hash

ProviderFactory = Callable[[ProviderPolicy], PlanningProvider]


def configured_provider(policy: ProviderPolicy) -> PlanningProvider:
    key = policy.api_key.get_secret_value() if policy.api_key else None
    if key == API_CREDENTIAL_MARKER:
        raise ProviderError("PLANNING_PROVIDER_UNAVAILABLE", usage_unknown=False)
    return policy.adapter(key)


def priced_usage(
    usage: Usage,
    model: ModelPolicy,
    *,
    request_id: str | None = None,
    resolved_model: str | None = None,
    final: bool = True,
) -> PlanningUsage:
    cost = None
    receipt_final = final and usage.valid
    if (
        receipt_final
        and usage.complete
        and model.input_microusd_per_million is not None
        and model.output_microusd_per_million is not None
    ):
        assert usage.input_tokens is not None and usage.output_tokens is not None
        cached, written = usage.cached_input_tokens or 0, usage.cache_write_tokens or 0
        cached_rate = model.cached_input_microusd_per_million
        if cached_rate is None:
            cached_rate = model.input_microusd_per_million
        write_rate = model.cache_write_microusd_per_million
        if not written or write_rate is not None:
            # Normalized input includes reads and writes. Write prices are total
            # rates; charging ordinary input again would double bill those tokens.
            unattributed_rate = model.input_microusd_per_million
            # Missing optional detail remains None in the receipt. When a write
            # ceiling is configured, conservatively bound an unspecified split.
            if usage.cache_write_tokens is None and write_rate is not None:
                unattributed_rate = max(unattributed_rate, write_rate)
            if usage.cached_input_tokens is None:
                unattributed_rate = max(unattributed_rate, cached_rate)
            numerator = (
                (usage.input_tokens - cached - written) * unattributed_rate
                + cached * cached_rate
                + written * (write_rate or 0)
                + usage.output_tokens * model.output_microusd_per_million
            )
            cost = (numerator + 999_999) // 1_000_000
    return PlanningUsage(
        usage,
        cost_microusd=cost,
        provider_request_id=request_id,
        resolved_model=resolved_model,
        usage_final=receipt_final,
    )


class PlanningWorker:
    def __init__(
        self,
        settings: PlanningWorkerSettings,
        jobs: PlanningJobs,
        *,
        provider_factory: ProviderFactory = configured_provider,
        stopping: threading.Event | None = None,
    ) -> None:
        self.settings, self.jobs, self.provider_factory = settings, jobs, provider_factory
        self.stopping = stopping or threading.Event()
        self.worker_id = "planning-" + uuid4().hex
        route = getattr(settings, "ai_node_route", None)
        allow_ai_node = settings.planning_external_processing_allowed or (
            route is not None and not route.external_processing
        )
        self.implementations = installed_kernel(
            python_image_digest=getattr(settings, "sandbox_image_digest", None)
            if getattr(settings, "python_nodes_enabled", False)
            else None,
            python_policy_version=getattr(settings, "sandbox_policy_version", "python-function-v1"),
            ai_node_model=getattr(settings, "ai_node_model", None) if allow_ai_node else None,
            ai_node_route=route,
            connector_broker_digest=getattr(settings, "connector_broker_digest", None)
            if getattr(settings, "connectors_enabled", False)
            else None,
        ).installed_implementations()

    def _policy(self, claim: PlanningClaim) -> tuple[ProviderPolicy, ModelPolicy]:
        for provider in self.settings.provider_policies():
            if provider.id != claim.job.provider:
                continue
            for model in provider.models:
                if model.id == claim.job.model:
                    if (
                        claim.input_payload["model_policy_hash"] != policy_hash(provider, model)
                        or claim.job.policy_version != self.settings.planning_policy_version
                    ):
                        break
                    return provider, model
        raise PlanningCompileError("PLANNING_POLICY_CHANGED")

    def once(self) -> bool:
        claim = self.jobs.claim(self.worker_id, self.settings.planning_lease_seconds)
        if claim is None:
            return False
        model: ModelPolicy | None = None
        try:
            payload = claim.input_payload
            branching = payload.get("purpose") in GRAPH_PURPOSES
            if not branching and not is_function_job(payload):
                raise PlanningCompileError("REPORT_PLANNING_RETIRED")
            if not branching and (
                not self.settings.python_nodes_enabled
                or ("python.function", "1.0.0") not in self.implementations
            ):
                raise PlanningCompileError("PYTHON_GENERATION_CONTEXT_INVALID")
            if not branching:
                captured_function(payload)
            provider_policy, model = self._policy(claim)
            if (
                provider_policy.external_processing
                and claim.job.workspace_id in self.settings.planning_external_workspace_denylist
            ):
                raise PlanningCompileError("PLANNING_EXTERNAL_PROCESSING_DISABLED")
            version, prompt_hash = (
                graph_prompt(payload) if branching else (function_version(payload), None)
            )
            catalog = (
                branching_catalog(self.implementations, authoring=version in AUTHORING_VERSIONS)
                if branching
                else catalog_snapshot(self.implementations)
            )
            if (
                claim.job.prompt_version != version
                or claim.job.prompt_hash != (prompt_hash or function_prompt_hash(version))
                or claim.job.schema_hash != canonical_hash(model_output_schema())
                or claim.job.catalog_hash != catalog["registry_hash"]
                or claim.job.context_hash != canonical_hash(payload["context"])
                or (
                    claim.job.input_hash != canonical_hash(payload)
                    or payload["catalog"] != catalog
                    or claim.job.workflow_id != UUID(payload["context"]["workflow_id"])
                    or claim.job.expected_draft_edit_token != payload["context"]["draft_edit_token"]
                )
                or branching
                and (
                    claim.job.consent_scope.get("workflow_structure_and_schemas") is not True
                    or provider_policy.external_processing
                    and claim.job.consent_scope.get("external_processing") is not True
                )
                or version in FUNCTION_REVIEW_VERSIONS
                and (
                    claim.job.consent_scope.get("function_source_and_schemas") is not True
                    or provider_policy.external_processing
                    and claim.job.consent_scope.get("external_processing") is not True
                )
            ):
                raise PlanningCompileError("PLANNING_CONTEXT_CHANGED")
            checkpoint = claim.checkpoint or {}
            repairs = tuple(checkpoint.get("repairs", []))
            model_request = branching_request if branching else function_request
            request = model_request(
                payload,
                model=model.id,
                max_output_tokens=self.settings.planning_max_output_tokens,
                timeout_seconds=self.settings.planning_timeout_seconds,
                repairs=repairs,
            )
            provider = self.provider_factory(provider_policy)
            last_heartbeat = 0.0
            lost = False

            def cancelled() -> bool:
                nonlocal last_heartbeat, lost
                now = time.monotonic()
                if self.stopping.is_set() or lost:
                    return True
                if now - last_heartbeat >= self.settings.planning_heartbeat_seconds:
                    last_heartbeat = now
                    try:
                        lost = not self.jobs.heartbeat(
                            claim.job.id, claim.lease_token, self.settings.planning_lease_seconds
                        )
                    except (SQLAlchemyError, RuntimeRoleError):
                        lost = True
                return lost

            if cancelled() or not self.jobs.mark_dispatched(claim.job.id, claim.lease_token):
                return True
            # Guided Actions display the validated result after generation.
            if (
                not branching
                and version != REQUIREMENTS_PROMPT_VERSION
                and version not in BATCH_GUIDED_FUNCTION_VERSIONS
                and provider.capabilities.native_streaming
            ):
                chunks: list[str] = []
                last_check = 0.0
                previous_source = ""

                def on_delta(delta: str) -> None:
                    nonlocal last_check, previous_source, lost
                    chunks.append(delta)
                    now = time.monotonic()
                    if lost or now - last_check < 0.35:
                        return
                    last_check = now
                    source = partial_function_source("".join(chunks))
                    if source and source != previous_source:
                        lost = not self.jobs.preview(claim.job.id, claim.lease_token, source)
                        previous_source = source

                reply = provider.stream(request, cancelled=cancelled, on_delta=on_delta)
            else:
                reply = provider.generate(request, cancelled=cancelled)
            usage = priced_usage(
                reply.usage, model, request_id=reply.request_id, resolved_model=reply.model
            )
            try:
                result = (
                    compile_branching_candidate(reply.text, payload, repairing=bool(repairs))
                    if branching
                    else compile_function_candidate(reply.text, payload)
                )
            except PlanningCompileError as error:
                issues = [
                    {
                        "code": issue.code,
                        "path": issue.path,
                        **({"message": issue.message} if version in AUTHORING_VERSIONS else {}),
                    }
                    for issue in error.issues[:20]
                ] or [{"code": error.code, "path": "/"}]
                # Keep repair data in its own retained private checkpoint. Large
                # invalid replies cannot expand a future request without bounds.
                next_repairs = (
                    list(repairs)
                    if repairs and error.code == "PLANNING_CLARIFICATION_INVALID"
                    else [{"candidate": reply.text[:16_000], "issues": issues}]
                )
                accepted = self.jobs.fail(
                    claim.job.id,
                    claim.lease_token,
                    error.code,
                    retryable=True,
                    usage=usage,
                    checkpoint={"repairs": next_repairs},
                )
            else:
                accepted = self.jobs.complete(
                    claim.job.id,
                    claim.lease_token,
                    result.kind.upper(),
                    result.model_dump(),
                    usage,
                )
            if not accepted:
                self.jobs.settle_usage(claim.attempt_id, claim.lease_token, usage)
        except ProviderError as error:
            usage = None
            if model is not None and error.usage is not None:
                usage = priced_usage(
                    error.usage, model, request_id=error.request_id, final=not error.usage_unknown
                )
            elif not error.usage_unknown:
                usage = PlanningUsage(
                    Usage(0, 0, 0),
                    cost_microusd=0
                    if model and model.input_microusd_per_million is not None
                    else None,
                )
            accepted = self.jobs.fail(
                claim.job.id,
                claim.lease_token,
                error.code,
                retryable=error.retryable,
                retry_after_seconds=2,
                usage=usage,
            )
            if not accepted and usage is not None:
                self.jobs.settle_usage(claim.attempt_id, claim.lease_token, usage)
        except (PlanningCompileError, ValueError, KeyError) as error:
            code = (
                error.code if isinstance(error, PlanningCompileError) else "PLANNING_INPUT_INVALID"
            )
            self.jobs.fail(claim.job.id, claim.lease_token, code)
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--reconcile-once", action="store_true")
    parser.add_argument("--purge-once", action="store_true")
    arguments = parser.parse_args()
    settings = PlanningWorkerSettings()
    database = create_database_engine(settings.planning_database_url.get_secret_value())
    stopping = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    jobs = PlanningJobs(database)
    worker = PlanningWorker(settings, jobs, stopping=stopping)
    try:
        if arguments.reconcile_once:
            jobs.reap()
        elif arguments.purge_once:
            jobs.purge_payloads()
        elif arguments.once:
            worker.once()
        else:
            while not stopping.is_set():
                try:
                    jobs.reap()
                    jobs.purge_payloads()
                    worked = worker.once()
                except (SQLAlchemyError, RuntimeRoleError):
                    # Never log exception strings: drivers can include private IO.
                    print("Planning dependency unavailable.", flush=True)
                    worked = False
                if not worked:
                    stopping.wait(settings.planning_poll_seconds)
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
