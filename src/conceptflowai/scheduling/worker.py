"""Admission-only recurring worker; database transactions contain no provider IO."""

import argparse
import sys
import time

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.config import SchedulerWorkerSettings
from conceptflowai.db import RuntimeRoleError, create_database_engine
from conceptflowai.nodes.registry import installed_kernel
from conceptflowai.scheduling.repository import verify_scheduler_worker_role
from conceptflowai.triggers.worker import process_due_json_triggers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Admit scheduled JSON workflows")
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
        verify_scheduler_worker_role(database)
        kernel = installed_kernel(
            settings.step_inline_json_max_bytes,
            python_image_digest=settings.sandbox_image_digest
            if settings.python_nodes_enabled
            else None,
            ai_node_model=settings.ai_node_model,
            ai_node_route=settings.ai_node_route,
            python_policy_version=settings.sandbox_policy_version,
            connector_broker_digest=settings.connector_broker_digest
            if settings.connectors_enabled
            else None,
        )
        while True:
            try:
                processed = process_due_json_triggers(settings, database, kernel)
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
