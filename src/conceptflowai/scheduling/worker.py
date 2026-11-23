"""Admission-only recurring worker; database transactions contain no provider IO."""

import argparse
import sys
import time

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.config import SchedulerWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.runtime.kernel import ExecutionKernel
from conceptflowai.runtime.service import RunAdmissionLimits
from conceptflowai.scheduling.repository import SchedulerJobs, SchedulingLimits


class SchedulerWorker:
    def __init__(
        self, settings: SchedulerWorkerSettings, jobs: SchedulerJobs, kernel: ExecutionKernel
    ) -> None:
        self.settings, self.jobs, self.kernel = settings, jobs, kernel
        self.run_limits = RunAdmissionLimits(
            settings.run_active_timeout_seconds,
            settings.runtime_max_active_runs,
            settings.run_artifact_max_bytes,
        )
        self.limits = SchedulingLimits(
            settings.scheduler_max_bindings_per_workspace,
            settings.input_collection_max_items,
            settings.scheduler_misfire_grace_seconds,
        )

    def run_once(self) -> int:
        if not self.settings.schedules_enabled or not self.settings.report_nodes_enabled:
            return 0
        processed = 0
        for binding_id in self.jobs.due_bindings(self.settings.scheduler_batch_size):
            outcome = self.jobs.advance(binding_id, self.kernel, self.run_limits, self.limits)
            if outcome is not None:
                processed += 1
        return processed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Admit bounded recurring reports with fresh inputs"
    )
    parser.add_argument("--once", action="store_true", help="Process one bounded due-binding batch")
    arguments = parser.parse_args(argv)
    try:
        settings = SchedulerWorkerSettings()
    except (ValidationError, ValueError):
        print(
            "Scheduler configuration invalid; review the separate worker environment.",
            file=sys.stderr,
        )
        return 2
    if not settings.schedules_enabled:
        print("Schedules disabled; no work admitted.")
        return 0
    database = create_database_engine(settings.scheduler_database_url.get_secret_value())
    try:
        worker = SchedulerWorker(
            settings,
            SchedulerJobs(database),
            installed_kernel(
                settings.step_inline_json_max_bytes,
                python_image_digest=settings.sandbox_image_digest
                if settings.python_nodes_enabled
                else None,
                include_reports=settings.report_nodes_enabled,
                ai_node_model=settings.ai_node_model,
                python_policy_version=settings.sandbox_policy_version,
                connector_broker_digest=settings.connector_broker_digest
                if settings.connectors_enabled
                else None,
            ),
        )
        while True:
            try:
                processed = worker.run_once()
                if settings.json_triggers_enabled:
                    from conceptflowai.triggers.worker import process_due_json_triggers

                    processed += process_due_json_triggers(settings, database, worker.kernel)
            except RuntimeRoleError:
                print("Scheduler requires its restricted database role.", file=sys.stderr)
                return 2
            except SQLAlchemyError:
                print(
                    "Scheduler dependency unavailable; committed work remains durable.",
                    file=sys.stderr,
                )
                if arguments.once:
                    return 1
                processed = 0
            if arguments.once:
                print(f"processed={processed}")
                return 0
            time.sleep(settings.scheduler_poll_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
