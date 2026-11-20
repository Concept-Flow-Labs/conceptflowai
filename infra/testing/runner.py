"""Guarded disposable-cluster bootstrap and sanitized Linux integration evidence."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

DATABASE_ROLES = {
    "MIGRATION_DATABASE_URL": "conceptflowai",
    "DATABASE_URL": "conceptflowai_app",
    "ARTIFACT_DATABASE_URL": "conceptflowai_artifact_worker",
    "RUNTIME_DATABASE_URL": "conceptflowai_runtime_worker",
    "PLANNING_DATABASE_URL": "conceptflowai_planning_worker",
    "DELIVERY_DATABASE_URL": "conceptflowai_delivery_worker",
    "SCHEDULER_DATABASE_URL": "conceptflowai_scheduler_worker",
    "CONNECTION_DATABASE_URL": "conceptflowai_connection_worker",
    "CONNECTOR_DATABASE_URL": "conceptflowai_connector_worker",
    "OPERATIONS_DATABASE_URL": "conceptflowai_purge_operator",
}
TEST_ARGUMENTS = [
    "tests/integration",
    "-m",
    "integration and not oidc",
    "--ignore=tests/integration/test_native_silo_restore.py",
    "--ignore=tests/integration/test_metadata_restore.py",
    "--ignore=tests/integration/test_local_oidc.py",
    "--ignore=tests/integration/test_beta_workload.py",
    "--junitxml=/evidence/private.junit.xml",
    "-ra",
]
DATABASE_TEST_FILES = [
    "tests/integration/test_tenancy.py",
    "tests/integration/test_tenancy_migrations.py",
    "tests/integration/test_identity_api.py",
    "tests/integration/test_login_limiter.py",
    "tests/integration/test_generated_artifact_trigger.py",
    "tests/integration/test_workflow_repository.py",
    "tests/integration/test_workflow_api.py",
    "tests/integration/test_workflow_library.py",
    "tests/integration/test_workflow_lifecycle.py",
    "tests/integration/test_workflow_lifecycle_migration.py",
    "tests/integration/test_workflow_portability.py",
    "tests/integration/test_template_catalog.py",
    "tests/integration/test_runtime_repository.py",
    "tests/integration/test_runtime_api.py",
    "tests/integration/test_planning_repository.py",
    "tests/integration/test_planning_api.py",
    "tests/integration/test_delivery_repository.py",
    "tests/integration/test_scheduling_repository.py",
    "tests/integration/test_scheduling_migration.py",
    "tests/integration/test_json_triggers.py",
    "tests/integration/test_connector_repository.py",
    "tests/integration/test_connection_repository.py",
    "tests/integration/test_connection_link_scope.py",
    "tests/integration/test_notifications.py",
    "tests/integration/test_workspace_lifecycle.py",
    "tests/integration/test_workspace_purge.py",
    "tests/integration/test_source_polling.py",
    "tests/integration/test_usage.py",
    "tests/integration/test_readiness.py",
]
DATABASE_EXCLUSION_REASON = (
    "Database/Redis scope only; object storage, IAM, report/artifact journeys, "
    "external OIDC and beta workload remain independent unverified gates."
)


class HarnessError(RuntimeError):
    """Only fixed error codes may cross the execution boundary."""


def test_arguments(environment: dict[str, str]) -> list[str]:
    profile = environment.get("CFA_ISOLATED_PROFILE", "normal")
    if profile not in {"normal", "beta", "database"} or environment.get(
        "CFA_BETA_WORKLOAD", "0"
    ) != ("1" if profile == "beta" else "0"):
        raise HarnessError("HARNESS_PROFILE_INVALID")
    if profile == "beta":
        return [
            "tests/integration/test_beta_workload.py",
            "-m",
            "integration and not oidc",
            "--junitxml=/evidence/private.junit.xml",
            "-ra",
        ]
    if profile == "database":
        return [
            *DATABASE_TEST_FILES,
            "-m",
            "integration and not oidc",
            "--junitxml=/evidence/private.junit.xml",
            "-ra",
        ]
    return list(TEST_ARGUMENTS)


def validate_environment(environment: dict[str, str]) -> None:
    test_arguments(environment)
    if not re.fullmatch(r"[0-9a-f]{32}", environment.get("CFA_ISOLATED_RUN_ID", "")):
        raise HarnessError("HARNESS_ID_INVALID")
    for key, role in DATABASE_ROLES.items():
        parsed = urlsplit(environment.get(key, ""))
        if (
            parsed.scheme != "postgresql"
            or parsed.hostname != "127.0.0.1"
            or parsed.port != 5432
            or parsed.username != role
            or not parsed.password
            or parsed.path != "/conceptflowai"
            or parsed.query
            or parsed.fragment
        ):
            raise HarnessError("HARNESS_DATABASE_ENDPOINT_INVALID")
    if environment.get("REDIS_URL") != "redis://127.0.0.1:56379/0":
        raise HarnessError("HARNESS_REDIS_ENDPOINT_INVALID")
    if environment.get("OBJECT_STORE_ENDPOINT") != "http://127.0.0.1:9000":
        raise HarnessError("HARNESS_STORAGE_ENDPOINT_INVALID")
    if environment.get("CFA_REQUIRE_INTEGRATION") != "1" or any(
        environment.get(key) == "1" for key in ("CFA_NATIVE_SILO_RESTORE", "CFA_TEST_OIDC")
    ):
        raise HarnessError("HARNESS_TEST_SCOPE_INVALID")
    if Path("/var/run/docker.sock").exists() or any(Path("/harness").glob(".env*")):
        raise HarnessError("HARNESS_PRIVATE_INPUT_PRESENT")
    if shutil.which("ps") is None:
        raise HarnessError("HARNESS_PROCESS_TOOLS_MISSING")


def redact(text: str, environment: dict[str, str]) -> str:
    # Include passwords from derived disposable-database URLs, not just exact DSNs.
    secrets = {
        value
        for key, value in environment.items()
        if value and any(part in key for part in ("PASSWORD", "SECRET", "ACCESS_KEY"))
    }
    for key in DATABASE_ROLES:
        value = environment.get(key, "")
        if password := urlsplit(value).password:
            secrets.add(password)
    text = re.sub(
        r"(?:postgres(?:ql)?(?:\+psycopg)?|redis)://[^\s<>\"']+",
        "<redacted service URL>",
        text,
        flags=re.IGNORECASE,
    )
    for value in sorted(secrets, key=len, reverse=True):
        text = text.replace(value, "<redacted>")
    return re.sub(r"(?i)(password\s*[=:]\s*)[^\s,;]+", r"\1<redacted>", text)


def bootstrap(environment: dict[str, str]) -> None:
    import psycopg
    from psycopg import sql

    deadline = time.monotonic() + 60
    while True:
        try:
            connection = psycopg.connect(
                environment["MIGRATION_DATABASE_URL"], connect_timeout=2, autocommit=True
            )
            break
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                raise HarnessError("HARNESS_POSTGRES_READY_TIMEOUT") from None
            time.sleep(0.2)
    with connection:
        # Only a brand-new cluster with no non-template databases, app roles or
        # public relations can be initialized. URLs alone are not sufficient proof.
        databases = connection.execute(
            "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname"
        ).fetchall()
        relations = connection.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public'"
        ).fetchone()
        roles = connection.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'conceptflowai\\_%' ESCAPE '\\'"
        ).fetchone()
        if databases != [("conceptflowai",), ("postgres",)] or relations != (0,) or roles != (0,):
            raise HarnessError("HARNESS_CLUSTER_NOT_FRESH")
        connection.execute(Path("infra/compose/initdb/010-roles.sql").read_text())
        connection.execute(
            sql.SQL("ALTER ROLE conceptflowai_scheduler_worker PASSWORD {}").format(
                sql.Literal(urlsplit(environment["SCHEDULER_DATABASE_URL"]).password)
            )
        )
        connection.execute(
            sql.SQL("ALTER ROLE conceptflowai_connection_worker PASSWORD {}").format(
                sql.Literal(urlsplit(environment["CONNECTION_DATABASE_URL"]).password)
            )
        )
        connection.execute(
            sql.SQL("ALTER ROLE conceptflowai_connector_worker PASSWORD {}").format(
                sql.Literal(urlsplit(environment["CONNECTOR_DATABASE_URL"]).password)
            )
        )
        connection.execute(
            sql.SQL("ALTER ROLE conceptflowai_purge_operator PASSWORD {}").format(
                sql.Literal(urlsplit(environment["OPERATIONS_DATABASE_URL"]).password)
            )
        )
        connection.execute(
            "CREATE ROLE conceptflowai_operations_authorizer NOLOGIN NOSUPERUSER "
            "NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION"
        )
        connection.execute(
            "CREATE TABLE public.isolated_harness_identity (run_id text PRIMARY KEY)"
        )
        connection.execute(
            "INSERT INTO public.isolated_harness_identity VALUES (%s)",
            (environment["CFA_ISOLATED_RUN_ID"],),
        )


def run_tests(environment: dict[str, str], *, timeout_seconds: int = 1800) -> dict[str, object]:
    evidence = Path("/evidence")
    private_log = evidence / "private.pytest.log"
    started = time.monotonic()
    timed_out = False
    with private_log.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "pytest", *test_arguments(environment)],
            stdout=output,
            stderr=subprocess.STDOUT,
            env=environment,
            start_new_session=True,
        )
        try:
            return_code = process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
            return_code = 124
    # Raw pytest tracebacks can contain synthetic credentials. Never export them.
    if private_log.stat().st_size <= 32 * 1024 * 1024:
        (evidence / "pytest.log").write_text(
            redact(private_log.read_text(errors="replace"), environment)
        )
    else:
        (evidence / "pytest.log").write_text("HARNESS_TEST_LOG_SIZE_EXCEEDED\n")
        return_code = 1
    private_log.unlink()
    counts: dict[str, int] = {}
    junit = evidence / "private.junit.xml"
    if junit.exists() and junit.stat().st_size <= 32 * 1024 * 1024:
        tree = ElementTree.parse(junit)
        for element in tree.iter():
            if element.text:
                element.text = redact(element.text, environment)
            if element.tail:
                element.tail = redact(element.tail, environment)
            for key, value in list(element.attrib.items()):
                element.set(key, redact(value, environment))
            if element.tag == "testsuite":
                for name in ("tests", "errors", "failures", "skipped"):
                    counts[name] = counts.get(name, 0) + int(element.get(name, "0"))
        tree.write(evidence / "junit.xml", encoding="utf-8", xml_declaration=True)
    junit.unlink(missing_ok=True)
    return {
        "profile": environment.get("CFA_ISOLATED_PROFILE", "normal"),
        "selected_files": DATABASE_TEST_FILES
        if environment.get("CFA_ISOLATED_PROFILE") == "database"
        else test_arguments(environment)[:1],
        "excluded_reason": DATABASE_EXCLUSION_REASON
        if environment.get("CFA_ISOLATED_PROFILE") == "database"
        else "Native Docker restore and external OIDC require separate execution.",
        "status": "passed" if return_code == 0 and counts.get("tests", 0) > 0 else "failed",
        "exit_code": return_code,
        "timed_out": timed_out,
        "duration_seconds": round(time.monotonic() - started, 3),
        "counts": counts,
        "excluded": ["native Docker restore", "real OIDC"],
    }


def main() -> int:
    environment = dict(os.environ)
    summary: dict[str, object]
    try:
        validate_environment(environment)
        bootstrap(environment)
        summary = run_tests(environment)
    except Exception as error:
        # Do not serialize exception messages from drivers, provider responses or pytest.
        code = str(error) if isinstance(error, HarnessError) else "HARNESS_RUNNER_FAILED"
        summary = {"status": "failed", "code": code}
    Path("/evidence/summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
