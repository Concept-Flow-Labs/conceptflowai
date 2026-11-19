"""Diagnose IAM setup inside a fresh private PostgreSQL/Silo namespace only."""

import argparse
import json
import re
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import isolated_integration as host


def cleanup_previous(run_id: str) -> list[str]:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise host.HarnessError("HARNESS_PROBE_CLEANUP_ID_INVALID")
    docker = host.Docker(run_id)
    # Only the two specifically reviewed leftovers, never all resources or a prune.
    docker.resources = [
        host.Resource("volume", f"cfa-it-{run_id}-silodata", "silodata"),
        host.Resource("container", f"cfa-it-{run_id}-silo", "silo"),
    ]
    return docker.cleanup()


def execute(source_root: Path, cleanup_run: str | None) -> int:
    identifier = uuid4().hex
    evidence = Path(f"/private/tmp/cfa-silo-bootstrap-{identifier}.json")
    result: dict[str, object] = {
        "probe_id": identifier,
        "status": "failed",
        "steps": [],
        "no_host_ports": True,
        "no_development_services": True,
    }
    docker = host.Docker(identifier)
    started: dict[str, float] = {}
    silo: host.Resource | None = None

    def write() -> None:
        evidence.write_text(json.dumps(result, indent=2) + "\n")
        evidence.chmod(0o600)

    def progress(step: str, state: str) -> None:
        result["step"] = step
        steps = result["steps"]
        assert isinstance(steps, list)
        record: dict[str, object] = {"step": step, "state": state}
        if state in {"started", "starting"}:
            started[step] = time.monotonic()
        elif step in started:
            record["elapsed_seconds"] = round(time.monotonic() - started[step], 3)
        steps.append(record)
        write()
        print(json.dumps(record), flush=True)

    try:
        if cleanup_run:
            remaining = cleanup_previous(cleanup_run)
            result["previous_remaining_resources"] = remaining
            if remaining:
                raise host.HarnessError("HARNESS_PROBE_PREVIOUS_CLEANUP_INCOMPLETE")
        source = source_root.resolve() / "infra/compose/object-store"
        expected = [
            "api-policy.json",
            "worker-policy.json",
            "runtime-policy.json",
            "connection-policy.json",
            "cors.xml",
        ]
        if (source / "operations-policy.json").exists():
            expected.append("operations-policy.json")
        with tempfile.TemporaryDirectory(prefix="cfa-silo-bootstrap-") as directory:
            private = Path(directory)
            private.chmod(0o700)
            environment = private / "fixture.env"
            host.write_private_environment(environment, host.fixture_environment(identifier))
            bootstrap = private / "bootstrap"
            bootstrap.mkdir()
            for name in expected:
                path = source / name
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 65_536:
                    raise host.HarnessError("HARNESS_PROBE_POLICY_INVALID")
                (bootstrap / name).write_bytes(path.read_bytes())
            images = host.local_images(docker)
            result["images"] = {name: images[name] for name in ("postgres", "silo")}
            pgdata = docker.volume("pgdata")
            silodata = docker.volume("silodata")
            postgres = docker.container(
                "postgres",
                images["postgres"],
                "none",
                environment,
                mounts={"/var/lib/postgresql/data": pgdata},
                command=["postgres", "-c", "listen_addresses=127.0.0.1"],
            )
            progress("postgres", "starting")
            docker.start(postgres)
            host.wait_ready(
                docker, postgres, ["pg_isready", "-U", "conceptflowai", "-d", "conceptflowai"]
            )
            progress("postgres", "passed")
            silo = docker.container(
                "silo",
                images["silo"],
                "container:" + docker.require_owned(postgres)["Id"],
                environment,
                mounts={"/data": silodata},
                command=[
                    "server",
                    "/data",
                    "--address",
                    "127.0.0.1:9000",
                    "--console-address",
                    "127.0.0.1:9001",
                ],
            )
            progress("silo", "starting")
            docker.start(silo)
            host.wait_ready(
                docker,
                silo,
                [
                    "curl",
                    "--fail",
                    "--silent",
                    "--max-time",
                    "2",
                    "http://127.0.0.1:9000/minio/health/ready",
                ],
            )
            progress("silo", "passed")
            result["step_timeout_seconds"] = 45
            result["bootstrap_timeout_seconds"] = 180
            host.bootstrap_silo(
                docker,
                silo,
                bootstrap,
                progress,
                step_timeout_seconds=45,
                overall_timeout_seconds=180,
            )
            result["status"] = "passed"
    except host.HarnessError as error:
        result["code"] = str(error)
        step = result.get("step")
        if isinstance(step, str) and step in started:
            result["failed_step_elapsed_seconds"] = round(time.monotonic() - started[step], 3)
        if silo is not None:
            try:
                state = docker.require_owned(silo).get("State", {})
                result["silo_state"] = {
                    key: state[key] for key in ("Running", "OOMKilled", "ExitCode") if key in state
                }
            except host.HarnessError:
                result["silo_state_code"] = "HARNESS_PROBE_STATE_UNAVAILABLE"
    except (Exception, KeyboardInterrupt):
        result["code"] = "HARNESS_BOOTSTRAP_PROBE_FAILED"
    finally:
        result["remaining_resources"] = docker.cleanup()
        if result["remaining_resources"]:
            result["status"] = "failed"
        result["resources_removed"] = not result["remaining_resources"]
        write()
    print(
        json.dumps(
            {
                "status": result["status"],
                "code": result.get("code"),
                "evidence": str(evidence),
                "resources_removed": result["resources_removed"],
            }
        ),
        flush=True,
    )
    return 0 if result["status"] == "passed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--source-root", type=Path, default=host.ROOT)
    parser.add_argument("--cleanup-run")
    arguments = parser.parse_args()
    if not arguments.run:
        print("Plan only: fresh private PostgreSQL/Silo, fixed bounded IAM steps, owned cleanup.")
        return 0
    return execute(arguments.source_root, arguments.cleanup_run)


if __name__ == "__main__":
    raise SystemExit(main())
