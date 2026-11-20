"""Bounded JSON timer admission using the existing restricted scheduler login."""

from sqlalchemy import Engine

from conceptflowai.config import SchedulerWorkerSettings
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.service import RunAdmissionLimits
from conceptflowai.triggers.repository import JsonTriggerRepository


def process_due_json_triggers(
    settings: SchedulerWorkerSettings, engine: Engine, kernel: ExecutionKernel
) -> int:
    if (
        not settings.schedules_enabled
        or getattr(settings, "json_triggers_enabled", False) is not True
    ):
        return 0
    jobs = JsonTriggerRepository(
        engine,
        kernel,
        RunAdmissionLimits(
            settings.run_active_timeout_seconds,
            settings.runtime_max_active_runs,
            settings.run_artifact_max_bytes,
        ),
    )
    return sum(jobs.advance(identifier) for identifier in jobs.due(settings.scheduler_batch_size))
