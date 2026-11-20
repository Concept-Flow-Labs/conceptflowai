"""Prepare/run disposable Linux integrations without accessing development services.

Default execution prints a plan only. --run requires operator approval; this file
never invokes scheduler setup against an existing development database.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
LABEL = "io.conceptflowai.isolated-integration"
ROLE_LABEL = LABEL + ".role"
IMAGES = {
    "postgres": "postgres:17.12-bookworm",
    "redis": "redis:7.4.12-bookworm",
    "silo": "pgsty/silo:RELEASE.2026-11-12T00-00-00Z",
    "base": "conceptflowai-api:dev",
}
CONTEXT_ROOTS = ("src", "tests", "migrations", "packages")
CONTEXT_FILES = (
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "LICENSE",
    "alembic.ini",
    "hatch_build.py",
    "infra/testing/runner.Dockerfile",
    "infra/testing/runner.py",
    "infra/compose/initdb/010-roles.sql",
    "infra/compose/object-store/initialize.sh",
    "infra/compose/object-store/api-policy.json",
    "infra/compose/object-store/worker-policy.json",
    "infra/compose/object-store/runtime-policy.json",
    "infra/compose/object-store/connection-policy.json",
    "infra/compose/object-store/operations-policy.json",
    "infra/compose/object-store/cors.xml",
)
EXCLUDED_PARTS = {
    "node_modules",
    "__pycache__",
    ".venv",
    ".git",
    ".aws",
    ".codex",
    ".agents",
    ".cache",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
}
ALLOWED_SUFFIXES = {".py", ".json", ".mjs", ".ts", ".md", ".mako"}
CLEANUP_TIMEOUT_SECONDS = 90


class HarnessError(RuntimeError):
    """Only fixed, credential-free error codes are exposed."""


def docker_failure_code(output: bytes) -> str:
    # A bounded classifier preserves actionable setup failures without exporting
    # Docker/provider bodies, generated credentials, URLs or arbitrary log text.
    diagnostic = output[:65_536].lower()
    if b"s3:getbucketacl" in diagnostic and any(
        token in diagnostic for token in (b"unsupported", b"invalid action", b"not supported")
    ):
        return "HARNESS_SILO_UNSUPPORTED_GET_BUCKET_ACL_ACTION"
    return "HARNESS_DOCKER_COMMAND_FAILED"


def validate_beta_evidence(document: object) -> dict[str, Any]:
    keys = {
        "format",
        "status",
        "tenants",
        "report_runs",
        "runtime_workers",
        "crud_operations",
        "csv_data_rows",
        "cross_actor_checks",
        "cross_actor_denials",
        "provider_calls",
        "availability_claim",
        "elapsed_seconds",
        "peak_process_tree_rss_bytes",
        "metrics",
    }

    def require(condition: object) -> None:
        if not condition:
            raise HarnessError("HARNESS_BETA_EVIDENCE_INVALID")

    def integer(value: object, minimum: int, maximum: int) -> bool:
        return type(value) is int and minimum <= value <= maximum

    def number(value: object, maximum: float) -> bool:
        if type(value) is int:
            return 0 <= value <= maximum
        if type(value) is float:
            return 0 <= value <= maximum and math.isfinite(value)
        return False

    require(isinstance(document, dict) and set(document) == keys)
    assert isinstance(document, dict)
    require(document["format"] == "conceptflowai-beta-workload-v1")
    require(document["status"] in ("passed", "failed"))
    for name, maximum in (
        ("tenants", 3),
        ("report_runs", 30),
        ("crud_operations", 100),
        ("cross_actor_checks", 60),
    ):
        require(integer(document[name], 0, maximum))
    require(integer(document["cross_actor_denials"], 0, document["cross_actor_checks"]))
    require(type(document["runtime_workers"]) is int and document["runtime_workers"] == 2)
    require(type(document["csv_data_rows"]) is int and document["csv_data_rows"] == 200)
    require(type(document["provider_calls"]) is int and document["provider_calls"] == 0)
    require(document["availability_claim"] is False)
    require(number(document["elapsed_seconds"], 3600))
    require(integer(document["peak_process_tree_rss_bytes"], 0, 2**63 - 1))
    metrics = document["metrics"]
    require(isinstance(metrics, dict) and set(metrics) == {"crud_ms", "run_ms", "queue_age_ms"})
    for name, maximum in (("crud_ms", 100), ("run_ms", 30), ("queue_age_ms", 30)):
        metric = metrics[name]
        require(
            isinstance(metric, dict) and set(metric) == {"count", "p50", "p95", "max", "errors"}
        )
        require(integer(metric["count"], 0, maximum))
        require(integer(metric["errors"], 0, metric["count"]))
        require(all(number(metric[field], 3_600_000) for field in ("p50", "p95", "max")))
        require(metric["p50"] <= metric["p95"] <= metric["max"])
        require(metric["count"] > 0 or metric["max"] == 0)
    require(metrics["crud_ms"]["count"] == document["crud_operations"])
    require(metrics["run_ms"]["count"] <= document["report_runs"])
    require(metrics["queue_age_ms"]["count"] <= document["report_runs"])
    if document["status"] == "passed":
        require(
            all(
                document[name] == value
                for name, value in (
                    ("tenants", 3),
                    ("report_runs", 30),
                    ("crud_operations", 100),
                    ("cross_actor_checks", 60),
                    ("cross_actor_denials", 60),
                )
            )
        )
        require(
            all(
                metrics[name]["count"] == count and metrics[name]["errors"] == 0
                for name, count in (("crud_ms", 100), ("run_ms", 30), ("queue_age_ms", 30))
            )
        )
    return document


def export_beta_evidence(source: Path, destination: Path) -> dict[str, Any]:
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 65_536:
        raise HarnessError("HARNESS_BETA_EVIDENCE_INVALID")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise HarnessError("HARNESS_BETA_EVIDENCE_INVALID")
            result[key] = value
        return result

    try:
        document = json.loads(source.read_text(), object_pairs_hook=unique)
        safe = validate_beta_evidence(document)
        destination.write_text(json.dumps(safe, sort_keys=True, allow_nan=False) + "\n")
        destination.chmod(0o600)
        return safe
    except (ValueError, TypeError, OverflowError):
        raise HarnessError("HARNESS_BETA_EVIDENCE_INVALID") from None


@dataclass(frozen=True)
class Resource:
    kind: Literal["container", "volume", "image", "image-tag"]
    name: str
    role: str
    identifier: str = ""


def stage_context(destination: Path, *, root: Path = ROOT) -> list[str]:
    root = root.resolve()
    paths = {Path(name) for name in CONTEXT_FILES}
    for name in CONTEXT_ROOTS:
        for source in (root / name).rglob("*"):
            relative = source.relative_to(root)
            if any(part in EXCLUDED_PARTS or part.startswith(".env") for part in relative.parts):
                continue
            if source.is_symlink():
                raise HarnessError("HARNESS_CONTEXT_SYMLINK_REJECTED")
            if source.is_file():
                if source.suffix not in ALLOWED_SUFFIXES and relative != Path(
                    "src/conceptflowai/py.typed"
                ):
                    raise HarnessError("HARNESS_CONTEXT_FILE_NOT_ALLOWLISTED")
                paths.add(relative)
    for relative in sorted(paths):
        source = root / relative
        # Reject directory symlinks too, even for explicitly allowlisted files.
        if any((root / parent).is_symlink() for parent in (relative, *relative.parents)):
            raise HarnessError("HARNESS_CONTEXT_SYMLINK_REJECTED")
        if not source.is_file() or source.stat().st_size > 32 * 1024 * 1024:
            raise HarnessError("HARNESS_CONTEXT_FILE_INVALID")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    return [str(path) for path in sorted(paths)]


def fixture_environment(run_id: str, profile: str = "normal") -> dict[str, str]:
    if profile not in {"normal", "beta", "database"}:
        raise HarnessError("HARNESS_PROFILE_INVALID")
    passwords = {
        "conceptflowai": secrets.token_hex(24),
        "conceptflowai_app": "conceptflowai-runtime-local",
        "conceptflowai_artifact_worker": "conceptflowai-artifact-worker-local",
        "conceptflowai_runtime_worker": "conceptflowai-runtime-worker-local",
        "conceptflowai_planning_worker": "conceptflowai-planning-worker-local",
        "conceptflowai_delivery_worker": "conceptflowai-delivery-worker-local",
        "conceptflowai_scheduler_worker": secrets.token_hex(24),
        "conceptflowai_connection_worker": secrets.token_hex(24),
        "conceptflowai_connector_worker": secrets.token_hex(24),
        "conceptflowai_purge_operator": secrets.token_hex(24),
    }
    keys = (
        "MIGRATION_DATABASE_URL",
        "DATABASE_URL",
        "ARTIFACT_DATABASE_URL",
        "RUNTIME_DATABASE_URL",
        "PLANNING_DATABASE_URL",
        "DELIVERY_DATABASE_URL",
        "SCHEDULER_DATABASE_URL",
        "CONNECTION_DATABASE_URL",
        "CONNECTOR_DATABASE_URL",
        "OPERATIONS_DATABASE_URL",
    )
    environment = {
        key: f"postgresql://{role}:{password}@127.0.0.1:5432/conceptflowai"
        for key, (role, password) in zip(keys, passwords.items(), strict=True)
    }
    environment.update(
        {
            "CFA_ISOLATED_RUN_ID": run_id,
            "CFA_ISOLATED_PROFILE": profile,
            "CFA_BETA_WORKLOAD": "1" if profile == "beta" else "0",
            "POSTGRES_USER": "conceptflowai",
            "POSTGRES_DB": "conceptflowai",
            "POSTGRES_PASSWORD": passwords["conceptflowai"],
            "REDIS_URL": "redis://127.0.0.1:56379/0",
            "OBJECT_STORE_ENDPOINT": "http://127.0.0.1:9000",
            "OBJECT_STORE_REGION": "us-east-1",
            "OBJECT_STORE_BUCKET": "conceptflowai-dev",
            "OBJECT_STORE_ACCESS_KEY": "conceptflowai-local",
            "OBJECT_STORE_SECRET_KEY": "conceptflowai-object-local-secret",
            "OBJECT_STORE_WORKER_ACCESS_KEY": "conceptflowai-worker",
            "OBJECT_STORE_WORKER_SECRET_KEY": "conceptflowai-object-worker-secret",
            "OBJECT_STORE_RUNTIME_ACCESS_KEY": "conceptflowai-runtime",
            "OBJECT_STORE_RUNTIME_SECRET_KEY": "conceptflowai-object-runtime-secret",
            "OBJECT_STORE_CONNECTION_ACCESS_KEY": "cfa-source-" + run_id[:16],
            "OBJECT_STORE_CONNECTION_SECRET_KEY": secrets.token_hex(24),
            "OBJECT_STORE_OPERATIONS_ACCESS_KEY": "cfa-ops-" + run_id[:16],
            "OBJECT_STORE_OPERATIONS_SECRET_KEY": secrets.token_hex(24),
            "CFA_OBJECT_STORE_TEST_ADMIN_ACCESS_KEY": "conceptflowai-root",
            "CFA_OBJECT_STORE_TEST_ADMIN_SECRET_KEY": "conceptflowai-object-root-local-secret",
            "MINIO_ROOT_USER": "conceptflowai-root",
            "MINIO_ROOT_PASSWORD": "conceptflowai-object-root-local-secret",
            "MINIO_BROWSER": "off",
            "APP_ENV": "test",
            "CFA_REQUIRE_INTEGRATION": "1",
            "CFA_NATIVE_SILO_RESTORE": "0",
            "CFA_TEST_OIDC": "0",
            "AWS_EC2_METADATA_DISABLED": "true",
            "NO_PROXY": "*",
        }
    )
    return environment


def write_private_environment(path: Path, environment: dict[str, str]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as output:
        for key, value in sorted(environment.items()):
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or any(c in value for c in "\n\r\x00"):
                raise HarnessError("HARNESS_ENVIRONMENT_INVALID")
            output.write(f"{key}={value}\n")


def owned(document: dict[str, Any], resource: Resource, run_id: str) -> bool:
    if resource.kind == "image-tag":
        # Docker tags have no independent labels: this exact fresh alias was
        # recorded before tagging an already-resolved image ID. Never own the image.
        return (
            resource.name == f"cfa-it-{run_id}-base:temporary"
            and resource.role == "base-alias"
            and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", resource.identifier))
            and document.get("Id") == resource.identifier
            and resource.name in (document.get("RepoTags") or [])
        )
    config = document.get("Config", {}) if resource.kind != "volume" else document
    if not isinstance(config, dict):
        return False
    labels = config.get("Labels") or {}
    name = document.get("Name", "")
    if not isinstance(labels, dict) or not isinstance(name, str):
        return False
    name = name.removeprefix("/")
    if resource.kind == "image":
        name_matches = resource.name in (document.get("RepoTags") or [])
    else:
        name_matches = name == resource.name
    return name_matches and labels.get(LABEL) == run_id and labels.get(ROLE_LABEL) == resource.role


def validate_container(document: dict[str, Any], *, network: str, mounts: dict[str, str]) -> None:
    host = document.get("HostConfig", {})
    if (
        host.get("NetworkMode") != network
        or host.get("PortBindings")
        or host.get("PublishAllPorts")
        or host.get("Privileged")
        or host.get("Binds")
    ):
        raise HarnessError("HARNESS_CONTAINER_ISOLATION_FAILED")
    actual = {}
    for mount in document.get("Mounts", []):
        if mount.get("Type") != "volume" or mount.get("RW") is not True:
            raise HarnessError("HARNESS_CONTAINER_MOUNT_INVALID")
        actual[mount.get("Destination")] = mount.get("Name")
    if actual != mounts:
        raise HarnessError("HARNESS_CONTAINER_MOUNT_INVALID")


@dataclass
class Docker:
    run_id: str
    resources: list[Resource] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict)
    cleanup_deadline: float | None = None

    def __post_init__(self) -> None:
        self.environment = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CONTEXT"}
        }

    def command(
        self, arguments: list[str], *, timeout: float = 30, optional: bool = False
    ) -> str | None:
        if self.cleanup_deadline is not None:
            timeout = min(timeout, self.cleanup_deadline - time.monotonic())
            if timeout <= 0:
                raise HarnessError("HARNESS_CLEANUP_DEADLINE_EXCEEDED")
        try:
            completed = subprocess.run(
                ["docker", *arguments],
                input=b"",
                capture_output=True,
                env=self.environment,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise HarnessError("HARNESS_DOCKER_COMMAND_TIMED_OUT") from None
        except (OSError, subprocess.SubprocessError):
            raise HarnessError("HARNESS_DOCKER_COMMAND_UNAVAILABLE") from None
        if completed.returncode:
            if optional:
                return None
            raise HarnessError(docker_failure_code(completed.stdout + completed.stderr))
        if len(completed.stdout) > 2 * 1024 * 1024:
            raise HarnessError("HARNESS_DOCKER_OUTPUT_LIMIT")
        return completed.stdout.decode("utf-8", errors="replace").strip()

    def inspect(self, resource: Resource) -> dict[str, Any] | None:
        # A failed inspect may mean an unavailable daemon, not an absent resource.
        # First obtain a successful bounded inventory; never call that cleanup success.
        if resource.kind == "container":
            arguments = ["container", "ls", "--all", "--format", "{{.Names}}"]
        elif resource.kind == "volume":
            arguments = ["volume", "ls", "--format", "{{.Name}}"]
        else:
            arguments = ["image", "ls", "--format", "{{.Repository}}:{{.Tag}}"]
        names = self.command(arguments)
        if names is None or resource.name not in names.splitlines():
            return None
        kind = "image" if resource.kind == "image-tag" else resource.kind
        result = self.command([kind, "inspect", resource.name])
        try:
            documents = json.loads(result or "null")
            if (
                isinstance(documents, list)
                and len(documents) == 1
                and isinstance(documents[0], dict)
            ):
                return documents[0]
        except (ValueError, TypeError):
            pass
        raise HarnessError("HARNESS_DOCKER_RESPONSE_INVALID")

    def labels(self, role: str) -> list[str]:
        return ["--label", f"{LABEL}={self.run_id}", "--label", f"{ROLE_LABEL}={role}"]

    def fresh(self, resource: Resource) -> None:
        if self.inspect(resource) is not None:
            raise HarnessError("HARNESS_RESOURCE_ALREADY_EXISTS")
        # Record attempted creation before executing, including a lost CLI response.
        self.resources.append(resource)

    def require_owned(self, resource: Resource) -> dict[str, Any]:
        document = self.inspect(resource)
        if document is None or not owned(document, resource, self.run_id):
            raise HarnessError("HARNESS_RESOURCE_OWNERSHIP_FAILED")
        return document

    def base_alias(self, identifier: str) -> Resource:
        resource = Resource(
            "image-tag", f"cfa-it-{self.run_id}-base:temporary", "base-alias", identifier
        )
        self.fresh(resource)
        self.command(["image", "tag", identifier, resource.name])
        self.require_owned(resource)
        return resource

    def volume(self, role: str) -> Resource:
        resource = Resource("volume", f"cfa-it-{self.run_id}-{role}", role)
        self.fresh(resource)
        self.command(["volume", "create", "--driver=local", *self.labels(role), resource.name])
        document = self.require_owned(resource)
        if document.get("Driver") != "local" or document.get("Options"):
            raise HarnessError("HARNESS_VOLUME_DRIVER_INVALID")
        return resource

    def container(
        self,
        role: str,
        image: str,
        network: str,
        envfile: Path,
        *,
        mounts: dict[str, Resource] | None = None,
        command: list[str] | None = None,
    ) -> Resource:
        resource = Resource("container", f"cfa-it-{self.run_id}-{role}", role)
        self.fresh(resource)
        arguments = [
            "container",
            "create",
            "--pull=never",
            "--name",
            resource.name,
            *self.labels(role),
            "--network",
            network,
            "--restart=no",
            "--log-driver=none",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=512",
            "--memory=2g",
            "--memory-swap=2g",
            "--cpus=2",
            "--env-file",
            str(envfile),
        ]
        for destination, volume in (mounts or {}).items():
            self.require_owned(volume)
            arguments += [
                "--mount",
                f"type=volume,src={volume.name},dst={destination},volume-nocopy",
            ]
        if role == "runner":
            arguments += ["--cap-drop=ALL", "--tmpfs=/tmp:rw,nosuid,size=256m"]
        self.command([*arguments, image, *(command or [])])
        document = self.require_owned(resource)
        validate_container(
            document,
            network=network,
            mounts={destination: volume.name for destination, volume in (mounts or {}).items()},
        )
        if document.get("Image") != image:
            raise HarnessError("HARNESS_CONTAINER_IMAGE_CHANGED")
        return resource

    def start(self, resource: Resource) -> None:
        self.require_owned(resource)
        self.command(["container", "start", resource.name])

    def cleanup(self) -> list[str]:
        remaining = []
        self.cleanup_deadline = time.monotonic() + CLEANUP_TIMEOUT_SECONDS
        for resource in reversed(self.resources):
            try:
                document = self.inspect(resource)
                if document is None:
                    continue
                if not owned(document, resource, self.run_id):
                    remaining.append(resource.name)
                    continue
                kind = "image" if resource.kind == "image-tag" else resource.kind
                arguments = [kind, "rm"]
                if resource.kind == "image-tag":
                    # Removing the final tag can delete the underlying shared image.
                    # Retain the alias if another tag no longer protects that image.
                    other_tags = set(document.get("RepoTags") or []) - {resource.name}
                    if not other_tags:
                        remaining.append(resource.name)
                        continue
                    arguments.append("--no-prune")
                if resource.kind == "container":
                    arguments.append("--force")
                self.command([*arguments, resource.name], timeout=45)
                if self.inspect(resource) is not None:
                    remaining.append(resource.name)
            except HarnessError:
                remaining.append(resource.name)
        return remaining


def local_images(docker: Docker, profile: str = "normal") -> dict[str, str]:
    context = docker.environment.get("DOCKER_CONTEXT")
    host = docker.environment.get("DOCKER_HOST") if not context else None
    if host is None:
        host = docker.command(["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
    if not host or not host.startswith("unix:///") or any(c in host for c in "\r\n"):
        raise HarnessError("HARNESS_LOCAL_DOCKER_REQUIRED")
    images = {}
    for role, reference in IMAGES.items():
        if profile == "database" and role == "silo":
            continue
        identifier = docker.command(["image", "inspect", "--format", "{{.Id}}", reference])
        if identifier is None or not re.fullmatch(r"sha256:[0-9a-f]{64}", identifier):
            raise HarnessError("HARNESS_LOCAL_IMAGE_REQUIRED")
        images[role] = identifier
    return images


def wait_ready(docker: Docker, resource: Resource, command: list[str]) -> None:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if not docker.require_owned(resource).get("State", {}).get("Running"):
            raise HarnessError("HARNESS_SERVICE_STOPPED")
        if (
            docker.command(["container", "exec", resource.name, *command], optional=True)
            is not None
        ):
            return
        time.sleep(0.25)
    raise HarnessError("HARNESS_SERVICE_READY_TIMEOUT")


def bootstrap_steps(
    *, operations: bool = False, profile: Literal["normal", "beta", "browser"] = "normal"
) -> list[tuple[str, str]]:
    """Fixed public fixture setup only; generated secrets expand inside Silo."""
    if profile not in {"normal", "beta", "browser"}:
        raise HarnessError("HARNESS_PROFILE_INVALID")
    steps = [
        (
            "alias",
            'mcli alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"',
        ),
        ("bucket", "mcli mb --ignore-existing local/conceptflowai-dev"),
        ("versioning", "mcli version enable local/conceptflowai-dev"),
        ("private", "mcli anonymous set none local/conceptflowai-dev"),
        ("cors", "mcli cors set local/conceptflowai-dev /bootstrap/cors.xml"),
    ]
    for name, filename, user, secret in (
        ("api", "api-policy.json", "conceptflowai-local", "conceptflowai-object-local-secret"),
        (
            "artifact_worker",
            "worker-policy.json",
            "conceptflowai-worker",
            "conceptflowai-object-worker-secret",
        ),
        (
            "runtime",
            "runtime-policy.json",
            "conceptflowai-runtime",
            "conceptflowai-object-runtime-secret",
        ),
        (
            "source",
            "connection-policy.json",
            '"$OBJECT_STORE_CONNECTION_ACCESS_KEY"',
            '"$OBJECT_STORE_CONNECTION_SECRET_KEY"',
        ),
        *(
            [
                (
                    "operations",
                    "operations-policy.json",
                    '"$OBJECT_STORE_OPERATIONS_ACCESS_KEY"',
                    '"$OBJECT_STORE_OPERATIONS_SECRET_KEY"',
                )
            ]
            if operations
            else []
        ),
    ):
        if profile in {"beta", "browser"} and name in {"source", "operations"}:
            continue
        if profile == "browser":
            prefix = {
                "api": "OBJECT_STORE",
                "artifact_worker": "OBJECT_STORE_WORKER",
                "runtime": "OBJECT_STORE_RUNTIME",
            }[name]
            user, secret = f'"${prefix}_ACCESS_KEY"', f'"${prefix}_SECRET_KEY"'
        policy = "conceptflowai-" + ("artifact-worker" if name == "artifact_worker" else name)
        steps.extend(
            [
                (
                    name + "_policy",
                    f"mcli admin policy create local {policy} /bootstrap/{filename}",
                ),
                (name + "_user", f"mcli admin user add local {user} {secret}"),
                (name + "_attach", f"mcli admin policy attach local {policy} --user {user}"),
            ]
        )
    return steps


def bootstrap_silo(
    docker: Docker,
    silo: Resource,
    directory: Path,
    progress: Callable[[str, str], None],
    *,
    profile: Literal["normal", "beta", "browser"] = "normal",
    step_timeout_seconds: float = 45,
    overall_timeout_seconds: float = 180,
) -> None:
    """Attribute a bounded failure without exporting mcli output or credentials."""
    if (
        not 1 <= step_timeout_seconds <= 60
        or not step_timeout_seconds <= overall_timeout_seconds <= 300
    ):
        raise HarnessError("HARNESS_BOOTSTRAP_TIMEOUT_INVALID")
    steps = bootstrap_steps(
        operations=(directory / "operations-policy.json").is_file(), profile=profile
    )
    docker.require_owned(silo)
    docker.command(["container", "cp", str(directory), f"{silo.name}:/bootstrap"])
    deadline = time.monotonic() + overall_timeout_seconds
    for step, command in steps:
        progress(step, "started")
        timeout = min(step_timeout_seconds, deadline - time.monotonic())
        if timeout <= 0:
            raise HarnessError("HARNESS_BOOTSTRAP_DEADLINE_EXCEEDED")
        try:
            docker.command(
                ["container", "exec", silo.name, "/bin/sh", "-ec", command], timeout=timeout
            )
        except HarnessError as error:
            category = (
                "TIMED_OUT"
                if str(error) == "HARNESS_DOCKER_COMMAND_TIMED_OUT"
                else "UNAVAILABLE"
                if str(error) == "HARNESS_DOCKER_COMMAND_UNAVAILABLE"
                else "UNSUPPORTED_GET_BUCKET_ACL"
                if str(error) == "HARNESS_SILO_UNSUPPORTED_GET_BUCKET_ACL_ACTION"
                else "FAILED"
            )
            raise HarnessError(f"HARNESS_BOOTSTRAP_{step.upper()}_{category}") from None
        progress(step, "passed")


def plan(run_id: str, profile: str = "normal") -> dict[str, Any]:
    if profile not in {"normal", "beta", "database"}:
        raise HarnessError("HARNESS_PROFILE_INVALID")
    return {
        "mode": "plan-only-no-docker-operations",
        "run_id": run_id,
        "profile": profile,
        "project": f"cfa-it-{run_id}",
        "images": {
            role: image for role, image in IMAGES.items() if profile != "database" or role != "silo"
        },
        "containers": [
            f"cfa-it-{run_id}-{role}"
            for role in (
                ("postgres", "redis", "runner")
                if profile == "database"
                else ("postgres", "redis", "silo", "runner")
            )
        ],
        "volumes": [
            f"cfa-it-{run_id}-{role}"
            for role in (
                ("pgdata", "redisdata")
                if profile == "database"
                else ("pgdata", "redisdata", "silodata")
            )
        ],
        "network": "postgres=none; all others=container:<fresh postgres ID>",
        "host_ports": [],
        "host_volume_mounts": [],
        "docker_socket_in_runner": False,
        "redis_endpoint": "namespace-only 127.0.0.1:56379 (no host publication)",
        "build_base": "fresh UUID alias of resolved local API image ID; exact-ID checked",
        "cleanup_timeout_seconds": CLEANUP_TIMEOUT_SECONDS,
        "suite": (
            "tests/integration/test_beta_workload.py only; native restore and OIDC excluded"
            if profile == "beta"
            else "fixed database/Redis test file allowlist only; no Silo/IAM/storage verification"
            if profile == "database"
            else "tests/integration: integration and not oidc; native restore/OIDC/beta excluded"
        ),
        "development_scheduler_setup": "pending separate approval; untouched by this harness",
        "execution_requires": "operator review and --run",
    }


def execute(run_id: str, evidence: Path, profile: str = "normal") -> int:
    docker = Docker(run_id)
    summary: dict[str, Any] = {
        "run_id": run_id,
        "profile": profile,
        "started_at": datetime.now(UTC).isoformat(),
        "status": "failed",
        "phase": "preparation",
    }
    evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        with tempfile.TemporaryDirectory(prefix=f"cfa-it-{run_id}-") as temporary:
            private = Path(temporary)
            private.chmod(0o700)
            environment = fixture_environment(run_id, profile)
            envfile = private / "fixture.env"
            write_private_environment(envfile, environment)
            context = private / "context"
            context.mkdir()
            summary["context_files"] = stage_context(context)
            summary["phase"] = "local-image-validation"
            images = local_images(docker, profile)
            summary["image_ids"] = images
            base_alias = docker.base_alias(images["base"])
            image = Resource("image", f"cfa-it-{run_id}-runner:temporary", "runner-image")
            docker.fresh(image)
            summary["phase"] = "locked-runner-build"
            docker.command(
                [
                    "build",
                    "--pull=false",
                    "--build-arg",
                    f"BASE_IMAGE={base_alias.name}",
                    *docker.labels(image.role),
                    "--tag",
                    image.name,
                    "--file",
                    str(context / "infra/testing/runner.Dockerfile"),
                    str(context),
                ],
                timeout=900,
            )
            runner_image = docker.require_owned(image)["Id"]
            docker.require_owned(base_alias)
            pgdata, redisdata = (docker.volume(role) for role in ("pgdata", "redisdata"))
            summary["phase"] = "isolated-services"
            postgres = docker.container(
                "postgres",
                images["postgres"],
                "none",
                envfile,
                mounts={"/var/lib/postgresql/data": pgdata},
                command=["postgres", "-c", "listen_addresses=127.0.0.1"],
            )
            docker.start(postgres)
            wait_ready(
                docker, postgres, ["pg_isready", "-U", "conceptflowai", "-d", "conceptflowai"]
            )
            network = "container:" + docker.require_owned(postgres)["Id"]
            redis = docker.container(
                "redis",
                images["redis"],
                network,
                envfile,
                mounts={"/data": redisdata},
                command=[
                    "redis-server",
                    "--bind",
                    "127.0.0.1",
                    "--port",
                    "56379",
                    "--appendonly",
                    "yes",
                ],
            )
            docker.start(redis)
            wait_ready(docker, redis, ["redis-cli", "-p", "56379", "ping"])
            if profile != "database":
                silodata = docker.volume("silodata")
                silo = docker.container(
                    "silo",
                    images["silo"],
                    network,
                    envfile,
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
                docker.start(silo)
                wait_ready(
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
                bootstrap = context / "infra/compose/object-store"
                summary["phase"] = "loopback-iam-bootstrap"
                summary["bootstrap_steps"] = []
                summary["bootstrap_step_timeout_seconds"] = 45
                summary["bootstrap_overall_timeout_seconds"] = 180
                bootstrap_started: dict[str, float] = {}

                def bootstrap_progress(step: str, state: str) -> None:
                    summary["bootstrap_step"] = step
                    record: dict[str, Any] = {"step": step, "state": state}
                    if state == "started":
                        bootstrap_started[step] = time.monotonic()
                    elif step in bootstrap_started:
                        record["elapsed_seconds"] = round(
                            time.monotonic() - bootstrap_started[step], 3
                        )
                    summary["bootstrap_steps"].append(record)
                    print(
                        json.dumps({"phase": "loopback-iam-bootstrap", **record}),
                        flush=True,
                    )

                bootstrap_silo(
                    docker,
                    silo,
                    bootstrap,
                    bootstrap_progress,
                    profile="beta" if profile == "beta" else "normal",
                )
            runner = docker.container("runner", runner_image, network, envfile)
            summary["phase"] = "integration-suite"
            docker.start(runner)
            result = docker.command(["container", "wait", runner.name], timeout=1920)
            summary["phase"] = "sanitized-evidence-export"
            # Export only the three runner-produced sanitized files, never private logs/env.
            for name in ("summary.json", "pytest.log", "junit.xml"):
                docker.require_owned(runner)
                docker.command(
                    ["container", "cp", f"{runner.name}:/evidence/{name}", str(evidence / name)],
                    optional=True,
                )
            if profile == "beta":
                raw_beta = private / "private-beta-workload.json"
                docker.require_owned(runner)
                docker.command(
                    [
                        "container",
                        "cp",
                        f"{runner.name}:/evidence/beta-workload.json",
                        str(raw_beta),
                    ],
                    optional=True,
                )
                beta = export_beta_evidence(raw_beta, evidence / "beta-workload.json")
                summary["beta_status"] = beta["status"]
            if (evidence / "summary.json").exists():
                summary["tests"] = json.loads((evidence / "summary.json").read_text())
            summary["status"] = (
                "passed"
                if result == "0"
                and summary.get("tests", {}).get("status") == "passed"
                and (profile != "beta" or summary.get("beta_status") == "passed")
                else "failed"
            )
    except HarnessError as error:
        summary["code"] = str(error)
    except (Exception, KeyboardInterrupt):
        summary["code"] = "HARNESS_EXECUTION_FAILED"
    finally:
        summary["resources"] = [asdict(resource) for resource in docker.resources]
        summary["remaining_resources"] = docker.cleanup()
        if summary["remaining_resources"]:
            summary["status"] = "failed"
            summary["cleanup_code"] = "HARNESS_RESOURCE_CLEANUP_INCOMPLETE"
        summary["completed_at"] = datetime.now(UTC).isoformat()
        (evidence / "harness-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        for path in evidence.iterdir():
            if path.is_file():
                path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    print(
        json.dumps(
            {
                "status": summary["status"],
                "evidence": str(evidence),
                "remaining_resources": summary["remaining_resources"],
            }
        )
    )
    return 0 if summary["status"] == "passed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Execute after operator approval")
    parser.add_argument("--profile", choices=("normal", "beta", "database"), default="normal")
    parser.add_argument("--evidence-root", type=Path, default=ROOT / ".cache/isolated-integration")
    arguments = parser.parse_args(argv)
    run_id = uuid4().hex
    if not arguments.run:
        print(json.dumps(plan(run_id, arguments.profile), indent=2))
        return 0
    return execute(run_id, arguments.evidence_root.resolve() / run_id, arguments.profile)


if __name__ == "__main__":
    sys.exit(main())
