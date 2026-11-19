"""Prepare an explicitly started disposable local browser acceptance profile.

This is separate from the socket-free integration harness. Its default transport
uses held host-loopback sockets and exact-owned Docker-exec stdio relays, with no
Docker port publication. The existing identity server is never reconfigured.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import isolated_integration as isolated
from browser_host_relay import HELPER_SHA256, MAX_CONNECTIONS, RelayError, run_host_relay

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve()
STATE_ROOT = Path("/tmp").resolve()
LABEL = "io.conceptflowai.browser-fixture"
ROLE_LABEL = LABEL + ".role"
HEAD = "0017_workflow_lifecycle"
ORIGIN = "http://localhost:8000"
ROLES = {
    "DATABASE_URL": "conceptflowai_app",
    "ARTIFACT_DATABASE_URL": "conceptflowai_artifact_worker",
    "RUNTIME_DATABASE_URL": "conceptflowai_runtime_worker",
    "SCHEDULER_DATABASE_URL": "conceptflowai_scheduler_worker",
    "CONNECTION_DATABASE_URL": "conceptflowai_connection_worker",
    "PLANNING_DATABASE_URL": "conceptflowai_planning_worker",
    "DELIVERY_DATABASE_URL": "conceptflowai_delivery_worker",
    "OPERATIONS_DATABASE_URL": "conceptflowai_purge_operator",
}
PROCESS_ROLES = ("api", "artifact", "runtime", "scheduler")
CHILD_ROLES = (*PROCESS_ROLES, "relay")
WORKER_MODULES = {
    "artifact": "conceptflowai.artifacts.worker",
    "runtime": "conceptflowai.runtime.worker",
    "scheduler": "conceptflowai.scheduling.worker",
}
RELAY_PORTS = {"postgres": 5432, "redis": 56379, "silo": 9000}
MAX_RELAY_CONNECTIONS = MAX_CONNECTIONS
BROWSER_POLICY_FILES = ("api-policy.json", "worker-policy.json", "runtime-policy.json", "cors.xml")
BROWSER_STORAGE_ENV_KEYS = {
    "MINIO_ROOT_USER",
    "MINIO_ROOT_PASSWORD",
    "MINIO_BROWSER",
    "OBJECT_STORE_ACCESS_KEY",
    "OBJECT_STORE_SECRET_KEY",
    "OBJECT_STORE_WORKER_ACCESS_KEY",
    "OBJECT_STORE_WORKER_SECRET_KEY",
    "OBJECT_STORE_RUNTIME_ACCESS_KEY",
    "OBJECT_STORE_RUNTIME_SECRET_KEY",
}
FORBIDDEN_PORTS = {5432, 6379, 9000, 8000, 8081, 55432, 56379}


class FixtureError(RuntimeError):
    """Fixed safe codes only; no driver/provider or secret-bearing messages."""


def require(condition: object, code: str) -> None:
    if not condition:
        raise FixtureError(code)


def relay_failure_code(error: Exception) -> str:
    if isinstance(error, RelayError) and re.fullmatch(r"BROWSER_RELAY_[A-Z_]+", str(error)):
        return str(error)
    return "BROWSER_RELAY_FAILED"


def relay_failure_origin(error: Exception) -> dict[str, str | int]:
    origin: dict[str, str | int] = {
        "type": type(error).__name__
        if type(error)
        in {
            OSError,
            PermissionError,
            NameError,
            TypeError,
            KeyError,
            RuntimeError,
            AttributeError,
            ValueError,
            FileNotFoundError,
            RelayError,
        }
        else "Exception"
    }
    traceback = error.__traceback__
    while traceback is not None:
        code = traceback.tb_frame.f_code
        name = Path(code.co_filename).name
        if name in {
            "browser_fixture.py",
            "browser_host_relay.py",
            "browser_tcp_relay.py",
        } and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,79}", code.co_name):
            origin.update(file=name, function=code.co_name, line=traceback.tb_lineno)
        traceback = traceback.tb_next
    if isinstance(error, OSError) and type(error.errno) is int:
        origin["errno"] = error.errno
    return origin


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def write_private(path: Path, value: object) -> None:
    require(not path.is_symlink(), "BROWSER_PRIVATE_FILE_INVALID")
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(canonical(value) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def read_private(path: Path) -> dict[str, Any]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_size <= 1024 * 1024,
            "BROWSER_PRIVATE_FILE_INVALID",
        )
        value = json.loads(stream.read())
    require(isinstance(value, dict), "BROWSER_PRIVATE_FILE_INVALID")
    return value


def validate_checkpoint(root: Path) -> str:
    require(root.is_absolute() and root == root.resolve(), "BROWSER_SOURCE_ROOT_INVALID")
    manifest_path = root / "CHECKPOINT.json"
    require(not manifest_path.is_symlink(), "BROWSER_SOURCE_MANIFEST_INVALID")
    document = json.loads(manifest_path.read_text())
    files = document.get("files")
    require(isinstance(files, dict) and 1 <= len(files) <= 2000, "BROWSER_SOURCE_MANIFEST_INVALID")
    for name, digest in files.items():
        relative = Path(name)
        require(
            not relative.is_absolute()
            and ".." not in relative.parts
            and isinstance(digest, str)
            and re.fullmatch(r"[0-9a-f]{64}", digest),
            "BROWSER_SOURCE_MANIFEST_INVALID",
        )
        path = root / relative
        require(
            not any((root / parent).is_symlink() for parent in (relative, *relative.parents))
            and path.is_file()
            and path.stat().st_size <= 32 * 1024 * 1024
            and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
            "BROWSER_SOURCE_CHANGED",
        )
    for directory in ("src", "migrations", "packages"):
        for path in (root / directory).rglob("*"):
            if "__pycache__" in path.parts:
                continue
            require(not path.is_symlink(), "BROWSER_SOURCE_SYMLINK_INVALID")
            if path.is_file():
                require(str(path.relative_to(root)) in files, "BROWSER_SOURCE_UNTRACKED_FILE")
    revisions = {}
    parents = set()
    for path in (root / "migrations/versions").glob("*.py"):
        fields = {}
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign | ast.AnnAssign):
                for target in node.targets if isinstance(node, ast.Assign) else (node.target,):
                    if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                        require(node.value is not None, "BROWSER_SOURCE_HEAD_INVALID")
                        fields[target.id] = ast.literal_eval(node.value)
        if "revision" in fields:
            revisions[fields["revision"]] = fields.get("down_revision")
            if fields.get("down_revision"):
                parents.add(fields["down_revision"])
    require(set(revisions) - parents == {HEAD}, "BROWSER_SOURCE_HEAD_INVALID")
    require(
        (root / "uv.lock").read_bytes() == (ROOT / "uv.lock").read_bytes(),
        "BROWSER_LOCKED_DEPENDENCIES_DIFFER",
    )
    realm = json.loads((ROOT / "infra/compose/keycloak/conceptflowai-realm.json").read_text())
    clients = [client for client in realm["clients"] if client["clientId"] == "conceptflowai-local"]
    require(
        len(clients) == 1
        and ORIGIN + "/api/v1/auth/callback" in clients[0]["redirectUris"]
        and ORIGIN in clients[0]["webOrigins"],
        "BROWSER_IDENTITY_REDIRECT_NOT_REGISTERED",
    )
    return hashlib.sha256(canonical(files)).hexdigest()


def stage_assets(source: Path, destination: Path | None = None) -> str:
    """Validate/hash a snapshot, optionally copying it into a read-only directory."""
    require(source.is_dir() and not source.is_symlink(), "BROWSER_ASSET_BUILD_MISSING")
    paths = sorted(path for path in source.rglob("*") if path.is_file() or path.is_symlink())
    require(1 <= len(paths) <= 256, "BROWSER_ASSET_LIMIT")
    allowed = {".html", ".js", ".css", ".svg", ".png", ".webp", ".woff", ".woff2", ".ico"}
    digests = {}
    total = 0
    for path in paths:
        relative = path.relative_to(source)
        require(
            not any((source / parent).is_symlink() for parent in (relative, *relative.parents))
            and not any(part.startswith(".") for part in relative.parts)
            and (path.suffix in allowed or relative == Path("assets/THIRD_PARTY_NOTICES.txt"))
            and (relative == Path("index.html") or relative.parts[0] == "assets"),
            "BROWSER_ASSET_FILE_INVALID",
        )
        total += path.stat().st_size
        require(total <= 10 * 1024 * 1024, "BROWSER_ASSET_LIMIT")
        data = path.read_bytes()
        if destination is not None:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o444)
        digests[str(relative)] = hashlib.sha256(data).hexdigest()
    require("index.html" in digests and (source / "assets").is_dir(), "BROWSER_ASSET_BUILD_MISSING")
    if destination is not None:
        for path in sorted(destination.rglob("*"), reverse=True):
            if path.is_dir():
                path.chmod(0o555)
        destination.chmod(0o555)
    return hashlib.sha256(canonical(digests)).hexdigest()


@dataclass(frozen=True)
class Resource:
    kind: Literal["container", "volume", "network"]
    name: str
    role: str


def owned(document: dict[str, Any], resource: Resource, identifier: str) -> bool:
    labels = (
        document.get("Config", {}).get("Labels", {})
        if resource.kind == "container"
        else document.get("Labels", {})
    )
    return (
        re.fullmatch(r"[0-9a-f]{32}", identifier) is not None
        and resource.name == f"cfa-browser-{identifier}-{resource.role}"
        and document.get("Name", "").removeprefix("/") == resource.name
        and labels.get(LABEL) == identifier
        and labels.get(ROLE_LABEL) == resource.role
    )


def validate_container(
    document: dict[str, Any], network: Resource, mounts: dict[str, Resource], port: int
) -> int | None:
    config = document.get("HostConfig", {})
    bindings = config.get("PortBindings", {})
    require(
        config.get("NetworkMode") == network.name
        and not config.get("Privileged")
        and not config.get("Binds")
        and not config.get("PublishAllPorts")
        and config.get("RestartPolicy", {}).get("Name") == "no"
        and set(bindings) == {f"{port}/tcp"}
        and len(bindings[f"{port}/tcp"]) == 1
        and bindings[f"{port}/tcp"][0].get("HostIp") == "127.0.0.1",
        "BROWSER_CONTAINER_ISOLATION_FAILED",
    )
    actual = {}
    for mount in document.get("Mounts", []):
        require(mount.get("Type") == "volume" and mount.get("RW") is True, "BROWSER_MOUNT_INVALID")
        actual[mount.get("Destination")] = mount.get("Name")
    require(
        actual == {path: volume.name for path, volume in mounts.items()}, "BROWSER_MOUNT_INVALID"
    )
    ports = document.get("NetworkSettings", {}).get("Ports", {}).get(f"{port}/tcp")
    if not ports:
        return None
    require(len(ports) == 1 and ports[0].get("HostIp") == "127.0.0.1", "BROWSER_PORT_INVALID")
    mapped = ports[0].get("HostPort", "")
    require(isinstance(mapped, str) and mapped.isdecimal(), "BROWSER_PORT_INVALID")
    value = int(mapped)
    require(1024 <= value <= 65535 and value not in FORBIDDEN_PORTS, "BROWSER_PORT_INVALID")
    return value


class Docker:
    def __init__(self, identifier: str, persist: Any = None) -> None:
        self.identifier = identifier
        self.cli = isolated.Docker(identifier)
        self.resources: list[Resource] = []
        self.persist = persist or (lambda: None)

    def command(self, arguments: list[str], **kwargs: Any) -> str | None:
        return self.cli.command(arguments, **kwargs)

    def inspect(self, resource: Resource) -> dict[str, Any] | None:
        names = self.command(
            [
                resource.kind,
                "ls",
                *(["--all"] if resource.kind == "container" else []),
                "--format",
                "{{.Names}}" if resource.kind == "container" else "{{.Name}}",
            ]
        )
        if resource.name not in (names or "").splitlines():
            return None
        raw = self.command([resource.kind, "inspect", resource.name])
        values = json.loads(raw or "null")
        require(
            isinstance(values, list) and len(values) == 1 and isinstance(values[0], dict),
            "BROWSER_DOCKER_RESPONSE_INVALID",
        )
        return values[0]

    def require_owned(self, resource: Resource) -> dict[str, Any]:
        document = self.inspect(resource)
        require(
            document is not None and owned(document, resource, self.identifier),
            "BROWSER_RESOURCE_OWNERSHIP_FAILED",
        )
        assert document is not None
        return document

    def fresh(self, kind: Literal["container", "volume", "network"], role: str) -> Resource:
        resource = Resource(kind, f"cfa-browser-{self.identifier}-{role}", role)
        require(self.inspect(resource) is None, "BROWSER_RESOURCE_EXISTS")
        self.resources.append(resource)
        self.persist()
        return resource

    def labels(self, role: str) -> list[str]:
        return ["--label", f"{LABEL}={self.identifier}", "--label", f"{ROLE_LABEL}={role}"]

    def network(self) -> Resource:
        resource = self.fresh("network", "network")
        self.command(
            [
                "network",
                "create",
                "--internal",
                "--driver=bridge",
                *self.labels(resource.role),
                resource.name,
            ]
        )
        document = self.require_owned(resource)
        require(
            document.get("Driver") == "bridge" and document.get("Internal") is True,
            "BROWSER_NETWORK_INVALID",
        )
        return resource

    def volume(self, role: str) -> Resource:
        resource = self.fresh("volume", role)
        self.command(["volume", "create", "--driver=local", *self.labels(role), resource.name])
        document = self.require_owned(resource)
        require(
            document.get("Driver") == "local" and not document.get("Options"),
            "BROWSER_VOLUME_INVALID",
        )
        return resource

    def container(
        self,
        role: str,
        image: str,
        network: Resource,
        envfile: Path,
        volume: Resource,
        destination: str,
        port: int,
        command: list[str],
    ) -> tuple[Resource, int]:
        self.require_owned(network)
        self.require_owned(volume)
        resource = self.fresh("container", role)
        self.command(
            [
                "container",
                "create",
                "--pull=never",
                "--name",
                resource.name,
                *self.labels(role),
                "--network",
                network.name,
                "--publish",
                f"127.0.0.1:0:{port}",
                "--restart=no",
                "--log-driver=none",
                "--security-opt=no-new-privileges:true",
                "--pids-limit=512",
                "--memory=2g",
                "--memory-swap=2g",
                "--cpus=2",
                "--env-file",
                str(envfile),
                "--mount",
                f"type=volume,src={volume.name},dst={destination},volume-nocopy",
                image,
                *command,
            ]
        )
        document = self.require_owned(resource)
        require(document.get("Image") == image, "BROWSER_IMAGE_CHANGED")
        validate_container(document, network, {destination: volume}, port)
        self.command(["container", "start", resource.name])
        mapped = validate_container(
            self.require_owned(resource), network, {destination: volume}, port
        )
        require(mapped is not None, "BROWSER_PORT_UNASSIGNED")
        assert mapped is not None
        return resource, mapped

    def cleanup(self) -> list[str]:
        remaining = []
        self.cli.cleanup_deadline = time.monotonic() + 90
        order = sorted(
            reversed(self.resources),
            key=lambda item: {"container": 0, "volume": 1, "network": 2}[item.kind],
        )
        for resource in order:
            try:
                if self.inspect(resource) is None:
                    continue
                self.require_owned(resource)
                self.command(
                    [
                        resource.kind,
                        "rm",
                        *(["--force"] if resource.kind == "container" else []),
                        resource.name,
                    ]
                )
                require(self.inspect(resource) is None, "BROWSER_RESOURCE_REMAINS")
            except (FixtureError, isolated.HarnessError, ValueError):
                remaining.append(resource.name)
        return remaining

    def private_container(
        self,
        role: str,
        image: str,
        network: str,
        envfile: Path,
        mounts: dict[str, Resource],
        command: list[str],
    ) -> Resource:
        resource = self.fresh("container", role)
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
        if role == "relay":
            arguments.extend(
                [
                    "--cap-drop=ALL",
                    "--read-only",
                    "--no-healthcheck",
                    "--tmpfs=/tmp:rw,nosuid,noexec,size=8m",
                ]
            )
        for destination, volume in mounts.items():
            self.require_owned(volume)
            arguments.extend(
                ["--mount", f"type=volume,src={volume.name},dst={destination},volume-nocopy"]
            )
        self.command([*arguments, image, *command])
        document = self.require_owned(resource)
        require(document.get("Image") == image, "BROWSER_IMAGE_CHANGED")
        isolated.validate_container(
            document, network=network, mounts={path: volume.name for path, volume in mounts.items()}
        )
        self.command(["container", "start", resource.name])
        return resource


def clean_environment() -> dict[str, str]:
    return {
        "PATH": os.defpath,
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "*",
        "AWS_EC2_METADATA_DISABLED": "true",
    }


def validate_engine(version: str, operating_system: str, os_type: str) -> None:
    parsed = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\+[A-Za-z0-9.-]+)?", version)
    require(
        parsed is not None
        and tuple(map(int, parsed.groups())) >= (28, 0, 0)
        and operating_system == "Docker Desktop"
        and os_type == "linux",
        "BROWSER_LOCAL_DESKTOP_ENGINE_28_REQUIRED",
    )


def role_environments(
    identifier: str,
    source: Path,
    private: Path,
    ports: dict[str, int],
    passwords: dict[str, str],
    storage: dict[str, str],
) -> dict[str, dict[str, str]]:
    require(
        all(1024 <= port <= 65535 and port not in FORBIDDEN_PORTS for port in ports.values())
        and len(set(ports.values())) == 3,
        "BROWSER_BACKING_PORT_INVALID",
    )
    base = clean_environment() | {
        "PYTHONPATH": str(source / "src"),
        "CFA_BROWSER_FIXTURE_ID": identifier,
    }
    urls = {
        key: f"postgresql://{role}:{passwords[role]}@127.0.0.1:{ports['postgres']}/conceptflowai"
        for key, role in ROLES.items()
    }
    objects = {
        "OBJECT_STORE_ENDPOINT": f"http://127.0.0.1:{ports['silo']}",
        "OBJECT_STORE_REGION": "us-east-1",
        "OBJECT_STORE_BUCKET": "conceptflowai-dev",
        "OBJECT_STORE_TIMEOUT_SECONDS": "10",
    }
    redis = f"redis://:{passwords['redis']}@127.0.0.1:{ports['redis']}/0"
    return {
        "api": base
        | objects
        | {
            "DATABASE_URL": urls["DATABASE_URL"],
            "REDIS_URL": redis,
            "APP_ENV": "test",
            "DEPENDENCY_TIMEOUT_SECONDS": "10",
            "APP_PUBLIC_ORIGIN": ORIGIN,
            "API_PUBLIC_ORIGIN": ORIGIN,
            "WEB_ASSETS_DIRECTORY": str(private / "assets"),
            "OIDC_ISSUER_URL": "http://localhost:8081/realms/conceptflowai",
            "OIDC_CLIENT_ID": "conceptflowai-local",
            "ARTIFACTS_ENABLED": "true",
            "REPORT_NODES_ENABLED": "true",
            "SCHEDULES_ENABLED": "true",
            "CONNECTIONS_ENABLED": "true",
            "CONNECTION_PROVIDERS": "[]",
            "WORKSPACE_DELETION_REQUESTS_ENABLED": "true",
            "BACKUP_RETENTION_NOTICE": (
                "Disposable browser fixture only. No backup or physical purge worker is configured."
            ),
            "PLANNING_ENABLED": "false",
            "PLANNING_PROVIDERS": "[]",
            "DELIVERY_ENABLED": "false",
            "DELIVERY_PROVIDERS": "[]",
            "OBJECT_STORE_ACCESS_KEY": storage["api_user"],
            "OBJECT_STORE_SECRET_KEY": storage["api_secret"],
        },
        "artifact": base
        | objects
        | {
            "ARTIFACT_DATABASE_URL": urls["ARTIFACT_DATABASE_URL"],
            "OBJECT_STORE_WORKER_ACCESS_KEY": storage["artifact_user"],
            "OBJECT_STORE_WORKER_SECRET_KEY": storage["artifact_secret"],
        },
        "runtime": base
        | objects
        | {
            "RUNTIME_DATABASE_URL": urls["RUNTIME_DATABASE_URL"],
            "REDIS_URL": redis,
            "REPORT_NODES_ENABLED": "true",
            "OBJECT_STORE_RUNTIME_ACCESS_KEY": storage["runtime_user"],
            "OBJECT_STORE_RUNTIME_SECRET_KEY": storage["runtime_secret"],
        },
        "scheduler": base
        | {
            "SCHEDULER_DATABASE_URL": urls["SCHEDULER_DATABASE_URL"],
            "SCHEDULES_ENABLED": "true",
            "REPORT_NODES_ENABLED": "true",
        },
        "migration": base
        | {
            "MIGRATION_DATABASE_URL": f"postgresql://conceptflowai:{passwords['conceptflowai']}@127.0.0.1:{ports['postgres']}/conceptflowai"
        },
    }


def bootstrap_database(
    source: Path, environment: dict[str, str], passwords: dict[str, str]
) -> None:
    import psycopg
    from psycopg import sql

    with psycopg.connect(
        environment["MIGRATION_DATABASE_URL"],
        connect_timeout=10,
        autocommit=True,
        options="-c statement_timeout=60000 -c lock_timeout=10000",
    ) as connection:
        require(
            connection.execute(
                "SELECT datname FROM pg_database WHERE NOT datistemplate ORDER BY datname"
            ).fetchall()
            == [("conceptflowai",), ("postgres",)],
            "BROWSER_CLUSTER_NOT_FRESH",
        )
        require(
            connection.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n "
                "ON n.oid=c.relnamespace WHERE n.nspname='public'"
            ).fetchone()
            == (0,),
            "BROWSER_CLUSTER_NOT_FRESH",
        )
        require(
            connection.execute(
                "SELECT count(*) FROM pg_roles WHERE rolname LIKE 'conceptflowai\\_%' ESCAPE '\\'"
            ).fetchone()
            == (0,),
            "BROWSER_CLUSTER_NOT_FRESH",
        )
        connection.execute((source / "infra/compose/initdb/010-roles.sql").read_text())
        for role in ROLES.values():
            connection.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(passwords[role])
                )
            )
        connection.execute(
            "CREATE ROLE conceptflowai_operations_authorizer NOLOGIN NOSUPERUSER "
            "NOBYPASSRLS NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION"
        )
    process = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(source / "alembic.ini"), "upgrade", "head"],
        cwd=environment["CFA_BROWSER_WORKDIR"],
        env={key: value for key, value in environment.items() if key != "CFA_BROWSER_WORKDIR"},
        capture_output=True,
        timeout=120,
        check=False,
    )
    require(process.returncode == 0, "BROWSER_MIGRATION_FAILED")
    with psycopg.connect(environment["MIGRATION_DATABASE_URL"], connect_timeout=10) as connection:
        require(
            connection.execute("SELECT version_num FROM alembic_version").fetchall() == [(HEAD,)],
            "BROWSER_SCHEMA_HEAD_INVALID",
        )


def validate_process_environment(
    role: str,
    environment: dict[str, str],
    identifier: str,
    source: Path,
    private: Path,
    ports: dict[str, int],
) -> None:
    # Validate again at the process boundary: a copied/edited private config
    # must never redirect a worker toward a development endpoint or new provider.
    dummy_passwords = {name: "placeholder" for name in ("conceptflowai", "redis", *ROLES.values())}
    dummy_storage = {
        name: "placeholder"
        for name in (
            "api_user",
            "api_secret",
            "artifact_user",
            "artifact_secret",
            "runtime_user",
            "runtime_secret",
        )
    }
    template = role_environments(
        identifier, source, private, ports, dummy_passwords, dummy_storage
    )[role]
    require(
        set(environment) == set(template)
        and all(isinstance(value, str) for value in environment.values()),
        "BROWSER_CHILD_ENVIRONMENT_INVALID",
    )
    role_url = {
        "api": "DATABASE_URL",
        "artifact": "ARTIFACT_DATABASE_URL",
        "runtime": "RUNTIME_DATABASE_URL",
        "scheduler": "SCHEDULER_DATABASE_URL",
    }[role]
    for key, value in environment.items():
        if key == role_url:
            parsed = urlsplit(value)
            require(
                parsed.scheme == "postgresql"
                and parsed.hostname == "127.0.0.1"
                and parsed.port == ports["postgres"]
                and parsed.username == ROLES[role_url]
                and re.fullmatch(r"[0-9a-f]{48}", parsed.password or "")
                and parsed.path == "/conceptflowai"
                and not parsed.query
                and not parsed.fragment,
                "BROWSER_CHILD_DATABASE_INVALID",
            )
            require(
                value
                == f"postgresql://{ROLES[role_url]}:{parsed.password}@127.0.0.1:{ports['postgres']}/conceptflowai",
                "BROWSER_CHILD_DATABASE_INVALID",
            )
        elif key == "REDIS_URL":
            parsed = urlsplit(value)
            require(
                parsed.scheme == "redis"
                and parsed.hostname == "127.0.0.1"
                and parsed.port == ports["redis"]
                and parsed.username == ""
                and re.fullmatch(r"[0-9a-f]{48}", parsed.password or "")
                and parsed.path == "/0"
                and not parsed.query
                and not parsed.fragment,
                "BROWSER_CHILD_REDIS_INVALID",
            )
            require(
                value == f"redis://:{parsed.password}@127.0.0.1:{ports['redis']}/0",
                "BROWSER_CHILD_REDIS_INVALID",
            )
        elif key.startswith("OBJECT_STORE_") and key.endswith(("ACCESS_KEY", "SECRET_KEY")):
            require(
                1 <= len(value) <= 256 and all(32 <= ord(character) < 127 for character in value),
                "BROWSER_CHILD_CREDENTIAL_INVALID",
            )
        else:
            require(value == template[key], "BROWSER_CHILD_ENVIRONMENT_INVALID")


def process_identity(pid: int) -> str | None:
    result = subprocess.run(
        ["ps", "-ww", "-p", str(pid), "-o", "stat=", "-o", "lstart=", "-o", "command="],
        capture_output=True,
        timeout=3,
        check=False,
    )
    text = result.stdout.decode(errors="replace").strip()
    if result.returncode or not text or text.split()[0].startswith("Z"):
        return None
    # Runnable/sleeping status changes normally; only start time + argv fence PID reuse.
    return canonical_process_identity(text.split(maxsplit=1)[1])


def canonical_process_identity(identity: str) -> str:
    parts = identity.split(maxsplit=5)
    if len(parts) != 6:
        return identity
    executable, separator, arguments = parts[5].partition(" ")
    approved = {sys.executable, str(Path(sys.executable).resolve())}
    base_executable = getattr(sys, "_base_executable", sys.executable)
    require(isinstance(base_executable, str), "BROWSER_INTERPRETER_INVALID")
    base = Path(base_executable).resolve()
    approved.add(str(base))
    if sys.platform == "darwin":
        framework = base.parent.parent / "Resources/Python.app/Contents/MacOS/Python"
        if framework.is_file():
            approved.add(str(framework))
    if separator and executable in approved:
        # The macOS venv launcher execs the same installation's framework
        # interpreter. Keep the full start timestamp and every remaining arg.
        return " ".join(parts[:5]) + " " + sys.executable + " " + arguments
    return identity


def process_owned(record: dict[str, Any], identifier: str, private: Path) -> bool:
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 1 or record.get("role") not in CHILD_ROLES:
        return False
    current = process_identity(pid)
    recorded = record.get("identity")
    if (
        current is None
        or not isinstance(recorded, str)
        or current != canonical_process_identity(recorded)
    ):
        return False
    try:
        group = os.getpgid(pid)
    except ProcessLookupError:
        return False
    return group == pid and all(
        token in current.split()
        for token in (str(SCRIPT), "_child", identifier, str(private), record["role"])
    )


def reserve_api_listeners() -> list[socket.socket]:
    listeners = []
    try:
        for family, address in (
            (socket.AF_INET, ("127.0.0.1", 8000)),
            (socket.AF_INET6, ("::1", 8000)),
        ):
            listener = socket.socket(family, socket.SOCK_STREAM)
            listeners.append(listener)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            listener.bind(address)
            listener.listen(128)
        return listeners
    except BaseException:
        for listener in listeners:
            listener.close()
        raise FixtureError("BROWSER_LOOPBACK_PORT_BUSY_OR_UNAVAILABLE") from None


def start_process(
    role: str, identifier: str, private: Path, listeners: list[socket.socket] | None = None
) -> dict[str, Any]:
    descriptors = (
        tuple(listener.fileno() for listener in (listeners or []))
        if role in {"api", "relay"}
        else ()
    )
    require(
        len(descriptors) == (2 if role == "api" else 3 if role == "relay" else 0),
        "BROWSER_LISTENER_HANDOFF_INVALID",
    )
    process = subprocess.Popen(
        [
            sys.executable,
            str(SCRIPT),
            "_child",
            "--run-id",
            identifier,
            "--state-dir",
            str(private),
            "--role",
            role,
            *(
                ["--listen-fds", ",".join(str(value) for value in descriptors)]
                if descriptors
                else []
            ),
        ],
        cwd=private,
        env=clean_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        pass_fds=descriptors,
    )
    try:
        identity = process_identity(process.pid)
        require(identity is not None, "BROWSER_CHILD_START_FAILED")
    except BaseException:
        # The live Popen handle is still ours even if ps could not establish a
        # durable stop identity. Do not leave an unrecorded child behind.
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        raise
    return {"pid": process.pid, "role": role, "identity": identity}


def worker_main(role: str) -> int:
    require(role in WORKER_MODULES, "BROWSER_CHILD_SCOPE_INVALID")
    module = WORKER_MODULES[role]
    sys.argv = [module, *(["--no-cleanup"] if role == "artifact" else [])]
    # Spawned trusted-node targets must keep their importable module identity.
    return int(importlib.import_module(module).main())


def restart_runtime(private: Path) -> dict[str, Any]:
    private = state_directory(private)
    state = read_private(private / "state.json")
    identifier = state.get("run_id")
    require(
        isinstance(identifier, str) and private.name == f"cfa-browser-{identifier}",
        "BROWSER_STATE_ID_INVALID",
    )
    require(state.get("status") == "ready", "BROWSER_FIXTURE_NOT_READY")
    require(
        validate_checkpoint(Path(state["source_root"])) == state["source_sha256"],
        "BROWSER_SOURCE_CHANGED",
    )
    records = state.get("processes", [])
    require(
        [record["role"] for record in records].count("runtime") == 1
        and all(process_owned(record, identifier, private) for record in records),
        "BROWSER_PROCESS_OWNERSHIP_INVALID",
    )
    old = next(record for record in records if record["role"] == "runtime")
    require(
        stop_process(old, identifier, private, time.monotonic() + 20), "BROWSER_PROCESS_STOP_FAILED"
    )
    record = start_process("runtime", identifier, private)
    state["processes"] = [record if item["role"] == "runtime" else item for item in records]
    write_private(private / "state.json", state)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        require(process_owned(record, identifier, private), "BROWSER_CHILD_STOPPED")
        event_path = private / "runtime-events.json"
        if event_path.exists():
            event = read_private(event_path)
            if event.get("state") == "started" and event.get("pid") == record["pid"]:
                return {
                    "status": "ready",
                    "state_dir": str(private),
                    "role": "runtime",
                    "pid": record["pid"],
                    "owned_running": True,
                }
        time.sleep(0.1)
    raise FixtureError("BROWSER_CHILD_READY_TIMEOUT")


def refresh_config(config: dict[str, Any], source: Path, source_hash: str) -> dict[str, Any]:
    previous = Path(config["source_root"])
    old_files = json.loads((previous / "CHECKPOINT.json").read_text())["files"]
    new_files = json.loads((source / "CHECKPOINT.json").read_text())["files"]
    changed = {
        name
        for name in old_files.keys() | new_files.keys()
        if old_files.get(name) != new_files.get(name)
        and Path(name).parts[0] in {"src", "migrations", "packages"}
    }
    require(
        changed <= {"src/conceptflowai/api/app.py", "src/conceptflowai/api/workflows.py"},
        "BROWSER_REFRESH_SOURCE_SCOPE_INVALID",
    )
    return config | {
        "source_root": str(source),
        "source_sha256": source_hash,
        "environments": {
            role: environment | {"PYTHONPATH": str(source / "src")}
            for role, environment in config["environments"].items()
        },
    }


def wait_api_ready(state: dict[str, Any], private: Path, deadline: float) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while time.monotonic() < deadline:
        require(
            all(process_owned(record, state["run_id"], private) for record in state["processes"]),
            "BROWSER_CHILD_STOPPED",
        )
        try:
            with opener.open(
                "http://127.0.0.1:8000/health/ready",
                timeout=min(12, max(0.1, deadline - time.monotonic())),
            ) as response:
                if json.load(response).get("status") == "ready":
                    return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(0.1)
    raise FixtureError("BROWSER_API_READY_TIMEOUT")


def move_asset_snapshot(source: Path, destination: Path) -> None:
    require(
        source.parent == destination.parent
        and not source.is_symlink()
        and not destination.exists()
        and not destination.is_symlink(),
        "BROWSER_ASSET_PATH_INVALID",
    )
    require(
        all(
            re.fullmatch(r"assets(?:-(?:next|previous|rejected)-[0-9a-f]{32})?", path.name)
            for path in (source, destination)
        ),
        "BROWSER_ASSET_PATH_INVALID",
    )
    info = source.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid(), "BROWSER_ASSET_PATH_INVALID")
    # Darwin requires write permission on the moved directory itself. Only the
    # owner can traverse the private parent; all asset files remain mode0444.
    source.chmod(0o700)
    try:
        source.rename(destination)
    except BaseException:
        source.chmod(0o555)
        raise
    destination.chmod(0o555)


def refresh_api_assets(private: Path, source: Path, assets: Path) -> dict[str, Any]:
    """One owned API refresh; no Docker, migrations, data or credential changes."""
    private = state_directory(private)
    state = read_private(private / "state.json")
    identifier = state["run_id"]
    require(
        private.name == f"cfa-browser-{identifier}" and state["status"] == "ready",
        "BROWSER_FIXTURE_NOT_READY",
    )
    records = state["processes"]
    require(
        [item["role"] for item in records].count("api") == 1
        and all(process_owned(item, identifier, private) for item in records),
        "BROWSER_PROCESS_OWNERSHIP_INVALID",
    )
    config_path = private / "process-config.json"
    config = read_private(config_path)
    require(
        config["run_id"] == identifier
        and config["source_sha256"] == state["source_sha256"]
        and validate_checkpoint(Path(config["source_root"])) == state["source_sha256"],
        "BROWSER_SOURCE_CHANGED",
    )
    source_hash = validate_checkpoint(source)
    updated_config = refresh_config(config, source, source_hash)
    require(stage_assets(private / "assets") == state["assets_sha256"], "BROWSER_ASSET_CHANGED")
    suffix = uuid4().hex
    staged, previous = private / f"assets-next-{suffix}", private / f"assets-previous-{suffix}"
    asset_hash = stage_assets(assets, staged)
    old = next(item for item in records if item["role"] == "api")
    deadline = time.monotonic() + 90
    listeners: list[socket.socket] = []
    replacement: dict[str, Any] | None = None
    switched = False
    try:
        require(
            stop_process(old, identifier, private, min(deadline, time.monotonic() + 20)),
            "BROWSER_PROCESS_STOP_FAILED",
        )
        listeners = reserve_api_listeners()
        move_asset_snapshot(private / "assets", previous)
        switched = True
        move_asset_snapshot(staged, private / "assets")
        write_private(config_path, updated_config)
        replacement = start_process("api", identifier, private, listeners)
        updated = state | {
            "source_root": str(source),
            "source_sha256": source_hash,
            "assets_sha256": asset_hash,
            "processes": [replacement if item["role"] == "api" else item for item in records],
        }
        write_private(private / "state.json", updated)
        wait_api_ready(updated, private, min(deadline, time.monotonic() + 30))
        return {
            "status": "ready",
            "state_dir": str(private),
            "api_pid": replacement["pid"],
            "source_sha256": source_hash,
            "assets_sha256": asset_hash,
            "dependencies_changed": False,
            "credentials_changed": False,
        }
    except Exception as error:
        code = str(error) if isinstance(error, FixtureError) else "BROWSER_API_REFRESH_FAILED"
        recovered = False
        try:
            require(
                replacement is None
                or stop_process(
                    replacement, identifier, private, min(deadline, time.monotonic() + 15)
                ),
                "BROWSER_PROCESS_STOP_FAILED",
            )
            if switched:
                if (private / "assets").exists():
                    move_asset_snapshot(private / "assets", private / f"assets-rejected-{suffix}")
                move_asset_snapshot(previous, private / "assets")
            write_private(config_path, config)
            require(process_identity(old["pid"]) is None, "BROWSER_PROCESS_OWNERSHIP_INVALID")
            if not listeners:
                listeners = reserve_api_listeners()
            rollback = start_process("api", identifier, private, listeners)
            state["processes"] = [rollback if item["role"] == "api" else item for item in records]
            write_private(private / "state.json", state)
            wait_api_ready(state, private, min(deadline, time.monotonic() + 20))
            recovered = True
        except Exception:
            state["status"] = "refresh_failed"
            write_private(private / "state.json", state)
        return {
            "status": "failed",
            "code": code,
            "origin": relay_failure_origin(error),
            "rollback_ready": recovered,
            "state_dir": str(private),
        }
    finally:
        for listener in listeners:
            listener.close()


def stop_process(record: dict[str, Any], identifier: str, private: Path, deadline: float) -> bool:
    if process_identity(record["pid"]) is None:
        return True
    if not process_owned(record, identifier, private):
        return False
    os.killpg(record["pid"], signal.SIGINT)
    while time.monotonic() < deadline:
        if process_identity(record["pid"]) is None:
            return True
        time.sleep(0.1)
    if process_owned(record, identifier, private):
        os.killpg(record["pid"], signal.SIGKILL)
        for _ in range(10):
            if process_identity(record["pid"]) is None:
                return True
            time.sleep(0.1)
    return False


def state_directory(path: Path) -> Path:
    require(
        path.is_absolute()
        and path == path.resolve()
        and re.fullmatch(r"cfa-browser-[0-9a-f]{32}", path.name),
        "BROWSER_STATE_PATH_INVALID",
    )
    info = path.stat()
    require(
        path.parent == STATE_ROOT
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "BROWSER_STATE_PATH_INVALID",
    )
    return path


def stop(private: Path) -> dict[str, Any]:
    private = state_directory(private)
    state = read_private(private / "state.json")
    identifier = state.get("run_id")
    require(private.name == f"cfa-browser-{identifier}", "BROWSER_STATE_ID_INVALID")
    if state.get("status") == "stopped":
        # A completed fixture has no remaining authority. Never inspect a
        # subsequently reused host PID or recreate its former Docker inventory.
        return {
            "status": "stopped",
            "state_dir": str(private),
            "remaining_processes": [],
            "remaining_resources": [],
        }
    deadline = time.monotonic() + 20
    remaining_processes = [
        record["role"]
        for record in reversed(state.get("processes", []))
        if not stop_process(record, identifier, private, deadline)
    ]
    state["remaining_processes"] = remaining_processes
    if remaining_processes:
        # Resource cleanup is deliberately deferred, so do not report an empty
        # inventory merely because no Docker inspection has happened yet.
        state["remaining_resources"] = [item["name"] for item in state.get("resources", [])]
    else:
        docker = Docker(identifier)
        if state.get("resources"):
            endpoint = state.get("docker_host", "")
            require(
                isinstance(endpoint, str)
                and endpoint.startswith("unix:///")
                and not any(char in endpoint for char in "\n\r\x00"),
                "BROWSER_LOCAL_DOCKER_REQUIRED",
            )
            docker.cli.environment.pop("DOCKER_CONTEXT", None)
            docker.cli.environment["DOCKER_HOST"] = endpoint
        for item in state.get("resources", []):
            resource = Resource(**item)
            require(
                resource.kind in {"container", "volume", "network"}
                and resource.role
                in {
                    "postgres",
                    "redis",
                    "silo",
                    "relay",
                    "pgdata",
                    "redisdata",
                    "silodata",
                    "network",
                }
                and resource.name == f"cfa-browser-{identifier}-{resource.role}",
                "BROWSER_RESOURCE_LEDGER_INVALID",
            )
            docker.resources.append(resource)
        state["remaining_resources"] = docker.cleanup()
    state["status"] = (
        "stopped"
        if not remaining_processes and not state.get("remaining_resources")
        else "cleanup_incomplete"
    )
    if state["status"] == "stopped":
        for name in ("process-config.json", "postgres.env", "redis.env", "silo.env", "relay.env"):
            (private / name).unlink(missing_ok=True)
    write_private(private / "state.json", state)
    return {
        "status": state["status"],
        "state_dir": str(private),
        "remaining_processes": remaining_processes,
        "remaining_resources": state.get("remaining_resources", []),
    }


def create_dependencies(
    docker: Docker, images: dict[str, str], private: Path, transport: str
) -> tuple[Resource, Resource, dict[str, int]]:
    network = docker.network() if transport == "published" else None
    volumes = {role: docker.volume(role) for role in ("pgdata", "redisdata", "silodata")}
    ports: dict[str, int] = {}
    postgres_command = [
        "postgres",
        "-c",
        "listen_addresses=" + ("0.0.0.0" if network else "127.0.0.1"),
    ]
    if network:
        postgres, ports["postgres"] = docker.container(
            "postgres",
            images["postgres"],
            network,
            private / "postgres.env",
            volumes["pgdata"],
            "/var/lib/postgresql/data",
            5432,
            postgres_command,
        )
    else:
        postgres = docker.private_container(
            "postgres",
            images["postgres"],
            "none",
            private / "postgres.env",
            {"/var/lib/postgresql/data": volumes["pgdata"]},
            postgres_command,
        )
    isolated.wait_ready(
        docker, postgres, ["pg_isready", "-U", "conceptflowai", "-d", "conceptflowai"]
    )
    namespace = "container:" + docker.require_owned(postgres)["Id"]
    redis_port = 6379 if network else 56379
    redis_command = [
        "/bin/sh",
        "-ec",
        "exec redis-server --bind "
        + ("0.0.0.0" if network else "127.0.0.1")
        + f" --port {redis_port} --protected-mode yes --appendonly yes "
        '--requirepass "$FIXTURE_REDIS_PASSWORD"',
    ]
    if network:
        redis, ports["redis"] = docker.container(
            "redis",
            images["redis"],
            network,
            private / "redis.env",
            volumes["redisdata"],
            "/data",
            redis_port,
            redis_command,
        )
    else:
        redis = docker.private_container(
            "redis",
            images["redis"],
            namespace,
            private / "redis.env",
            {"/data": volumes["redisdata"]},
            redis_command,
        )
    isolated.wait_ready(
        docker,
        redis,
        [
            "/bin/sh",
            "-ec",
            f'REDISCLI_AUTH="$FIXTURE_REDIS_PASSWORD" redis-cli -p {redis_port} ping',
        ],
    )
    silo_command = [
        "server",
        "/data",
        "--address",
        ("0.0.0.0" if network else "127.0.0.1") + ":9000",
        "--console-address",
        "127.0.0.1:9001",
    ]
    if network:
        silo, ports["silo"] = docker.container(
            "silo",
            images["silo"],
            network,
            private / "silo.env",
            volumes["silodata"],
            "/data",
            9000,
            silo_command,
        )
    else:
        silo = docker.private_container(
            "silo",
            images["silo"],
            namespace,
            private / "silo.env",
            {"/data": volumes["silodata"]},
            silo_command,
        )
    isolated.wait_ready(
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
    return postgres, silo, ports


def reserve_backing_listeners() -> dict[str, socket.socket]:
    listeners = {}
    try:
        for name in RELAY_PORTS:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listeners[name] = listener
            listener.bind(("127.0.0.1", 0))
            listener.listen(MAX_RELAY_CONNECTIONS)
        return listeners
    except BaseException:
        for listener in listeners.values():
            listener.close()
        raise FixtureError("BROWSER_RELAY_LISTENER_UNAVAILABLE") from None


def wait_relay_ready(identifier: str, private: Path, record: dict[str, Any]) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        require(process_owned(record, identifier, private), "BROWSER_RELAY_STOPPED")
        path = private / "relay-events.json"
        if path.exists():
            event = read_private(path)
            if event.get("state") == "ready":
                return
            require(event.get("state") != "failed", "BROWSER_RELAY_START_FAILED")
        time.sleep(0.1)
    raise FixtureError("BROWSER_RELAY_READY_TIMEOUT")


def start(source: Path, assets: Path, transport: str = "relay") -> dict[str, Any]:
    require(transport in {"relay", "published"}, "BROWSER_TRANSPORT_INVALID")
    source = source.resolve()
    source_hash = validate_checkpoint(source)
    identifier = uuid4().hex
    private = STATE_ROOT / f"cfa-browser-{identifier}"
    private.mkdir(mode=0o700)
    state: dict[str, Any] = {
        "run_id": identifier,
        "status": "preparing",
        "source_root": str(source),
        "source_sha256": source_hash,
        "migration_head": HEAD,
        "origin": ORIGIN,
        "resources": [],
        "processes": [],
        "transport": transport,
    }
    write_private(private / "state.json", state)
    docker = Docker(identifier)

    def persist() -> None:
        state["resources"] = [asdict(resource) for resource in docker.resources]
        write_private(private / "state.json", state)

    docker.persist = persist
    listeners: list[socket.socket] = []
    backing_listeners: dict[str, socket.socket] = {}
    try:
        listeners = reserve_api_listeners()
        state["assets_sha256"] = stage_assets(assets.resolve(), private / "assets")
        images = isolated.local_images(docker.cli)
        endpoint = (
            docker.cli.environment.get("DOCKER_HOST")
            if not docker.cli.environment.get("DOCKER_CONTEXT")
            else None
        )
        endpoint = endpoint or docker.command(
            ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        )
        require(
            isinstance(endpoint, str)
            and endpoint.startswith("unix:///")
            and not any(char in endpoint for char in "\n\r\x00"),
            "BROWSER_LOCAL_DOCKER_REQUIRED",
        )
        docker.cli.environment.pop("DOCKER_CONTEXT", None)
        docker.cli.environment["DOCKER_HOST"] = endpoint
        state["docker_host"] = endpoint
        engine = docker.command(["version", "--format", "{{.Server.Version}}"])
        operating_system = docker.command(["info", "--format", "{{.OperatingSystem}}"])
        os_type = docker.command(["info", "--format", "{{.OSType}}"])
        if transport == "published":
            validate_engine(engine or "", operating_system or "", os_type or "")
        state["engine_version"] = engine
        state["images"] = {role: images[role] for role in ("postgres", "redis", "silo")}
        passwords = {
            role: secrets.token_hex(24) for role in ("conceptflowai", "redis", *ROLES.values())
        }
        fixture = isolated.fixture_environment(identifier)
        fixture["MINIO_ROOT_USER"] = "cfa-browser-root-" + identifier[:16]
        fixture["MINIO_ROOT_PASSWORD"] = secrets.token_urlsafe(40)
        for key in (
            "OBJECT_STORE_SECRET_KEY",
            "OBJECT_STORE_WORKER_SECRET_KEY",
            "OBJECT_STORE_RUNTIME_SECRET_KEY",
            "OBJECT_STORE_CONNECTION_SECRET_KEY",
        ):
            fixture[key] = secrets.token_hex(24)
        isolated.write_private_environment(
            private / "postgres.env",
            {
                "POSTGRES_USER": "conceptflowai",
                "POSTGRES_DB": "conceptflowai",
                "POSTGRES_PASSWORD": passwords["conceptflowai"],
            },
        )
        isolated.write_private_environment(
            private / "redis.env", {"FIXTURE_REDIS_PASSWORD": passwords["redis"]}
        )
        isolated.write_private_environment(
            private / "silo.env",
            {key: value for key, value in fixture.items() if key in BROWSER_STORAGE_ENV_KEYS},
        )
        postgres, silo, ports = create_dependencies(docker, images, private, transport)
        bootstrap = private / "bootstrap"
        bootstrap.mkdir()
        for name in BROWSER_POLICY_FILES:
            shutil.copyfile(source / "infra/compose/object-store" / name, bootstrap / name)
        state["bootstrap_steps"] = []

        def bootstrap_progress(step: str, status: str) -> None:
            state["bootstrap_steps"].append({"step": step, "state": status})
            persist()

        isolated.bootstrap_silo(docker, silo, bootstrap, bootstrap_progress, profile="browser")
        storage = {
            "api_user": fixture["OBJECT_STORE_ACCESS_KEY"],
            "api_secret": fixture["OBJECT_STORE_SECRET_KEY"],
            "artifact_user": fixture["OBJECT_STORE_WORKER_ACCESS_KEY"],
            "artifact_secret": fixture["OBJECT_STORE_WORKER_SECRET_KEY"],
            "runtime_user": fixture["OBJECT_STORE_RUNTIME_ACCESS_KEY"],
            "runtime_secret": fixture["OBJECT_STORE_RUNTIME_SECRET_KEY"],
        }
        relay_config = None
        if transport == "relay":
            isolated.write_private_environment(
                private / "relay.env", {"CFA_BROWSER_FIXTURE_ID": identifier}
            )
            namespace_owner_id = docker.require_owned(postgres)["Id"]
            relay = docker.private_container(
                "relay",
                images["base"],
                "container:" + namespace_owner_id,
                private / "relay.env",
                {},
                ["python", "-c", "import threading\nthreading.Event().wait(7200)"],
            )
            binary = shutil.which("docker")
            require(
                binary is not None
                and isinstance(endpoint, str)
                and endpoint.startswith("unix:///"),
                "BROWSER_LOCAL_DOCKER_REQUIRED",
            )
            relay_config = {
                "container_id": docker.require_owned(relay)["Id"],
                "namespace_owner_id": namespace_owner_id,
                "image_id": images["base"],
                "docker_binary": str(Path(binary).resolve()),
                "docker_host": endpoint,
                "helper_sha256": HELPER_SHA256,
            }
            backing_listeners = reserve_backing_listeners()
            ports = {
                name: listener.getsockname()[1] for name, listener in backing_listeners.items()
            }
        state["ports"] = ports
        persist()
        environments = role_environments(identifier, source, private, ports, passwords, storage)
        write_private(
            private / "process-config.json",
            {
                "run_id": identifier,
                "source_root": str(source),
                "source_sha256": source_hash,
                "environments": {role: environments[role] for role in PROCESS_ROLES},
                "relay": relay_config,
            },
        )
        if transport == "relay":
            state["processes"].append(
                start_process("relay", identifier, private, list(backing_listeners.values()))
            )
            persist()
            wait_relay_ready(identifier, private, state["processes"][-1])
        bootstrap_database(
            source, environments["migration"] | {"CFA_BROWSER_WORKDIR": str(private)}, passwords
        )
        for role in ("artifact", "runtime", "scheduler", "api"):
            state["processes"].append(start_process(role, identifier, private, listeners))
            persist()
        deadline = time.monotonic() + 30
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic() < deadline:
            require(
                all(process_owned(record, identifier, private) for record in state["processes"]),
                "BROWSER_CHILD_STOPPED",
            )
            try:
                with opener.open("http://127.0.0.1:8000/health/ready", timeout=12) as response:
                    ready = json.load(response)
                if ready.get("status") == "ready":
                    state["status"] = "ready"
                    persist()
                    return {
                        "status": "ready",
                        "state_dir": str(private),
                        "origin": ORIGIN,
                        "source_sha256": source_hash,
                        "assets_sha256": state["assets_sha256"],
                        "migration_head": HEAD,
                        "automatic_external_providers": False,
                    }
            except (OSError, ValueError, urllib.error.URLError):
                pass
            time.sleep(0.2)
        raise FixtureError("BROWSER_API_READY_TIMEOUT")
    except BaseException as error:
        state["code"] = (
            str(error)
            if isinstance(error, (FixtureError, isolated.HarnessError))
            else "BROWSER_START_FAILED"
        )
        persist()
        result = stop(private)
        return result | {"status": "failed", "code": state["code"]}
    finally:
        for listener in [*listeners, *backing_listeners.values()]:
            listener.close()


def child(role: str, identifier: str, private: Path, listen_fds: tuple[int, ...] = ()) -> int:
    require(
        len(set(listen_fds)) == (2 if role == "api" else 3 if role == "relay" else 0)
        and all(value >= 3 for value in listen_fds),
        "BROWSER_LISTENER_HANDOFF_INVALID",
    )
    private = state_directory(private)
    config = read_private(private / "process-config.json")
    require(
        role in CHILD_ROLES
        and config.get("run_id") == identifier
        and private.name == f"cfa-browser-{identifier}",
        "BROWSER_CHILD_SCOPE_INVALID",
    )
    source = Path(config["source_root"])
    require(validate_checkpoint(source) == config["source_sha256"], "BROWSER_SOURCE_CHANGED")
    if role == "relay":
        state = read_private(private / "state.json")
        require(state.get("run_id") == identifier, "BROWSER_STATE_ID_INVALID")
        sockets = [socket.socket(fileno=descriptor) for descriptor in listen_fds]
        by_name = {}
        for listener in sockets:
            for name, port in state["ports"].items():
                if listener.getsockname() == ("127.0.0.1", port):
                    by_name[name] = listener
        require(len(by_name) == len(sockets) == 3, "BROWSER_RELAY_LISTENER_INVALID")
        os.chdir(private)
        os.environ.clear()
        os.environ.update(clean_environment())
        log = private / "relay-events.json"
        try:
            run_host_relay(
                config["relay"],
                identifier,
                by_name,
                lambda: write_private(log, {"role": "relay", "state": "ready"}),
            )
        except (KeyboardInterrupt, SystemExit):
            write_private(log, {"role": "relay", "state": "stopped"})
            return 0
        except Exception as error:
            write_private(
                log,
                {
                    "role": "relay",
                    "state": "failed",
                    "code": relay_failure_code(error),
                    "origin": relay_failure_origin(error),
                },
            )
            return 1
        finally:
            for listener in sockets:
                listener.close()
        return 0
    environment = config["environments"][role]
    require(
        environment.get("CFA_BROWSER_FIXTURE_ID") == identifier
        and environment.get("PYTHONPATH") == str(source / "src"),
        "BROWSER_CHILD_ENVIRONMENT_INVALID",
    )
    state = read_private(private / "state.json")
    require(state.get("run_id") == identifier, "BROWSER_STATE_ID_INVALID")
    validate_process_environment(role, environment, identifier, source, private, state["ports"])
    os.environ.clear()
    os.environ.update(environment)
    os.chdir(private)
    sys.path.insert(0, str(source / "src"))
    log = private / f"{role}-events.json"
    write_private(log, {"role": role, "state": "started", "pid": os.getpid()})
    try:
        if role == "api":
            import uvicorn

            listeners = [socket.socket(fileno=descriptor) for descriptor in listen_fds]
            try:
                require(
                    {listener.getsockname()[:2] for listener in listeners}
                    == {("127.0.0.1", 8000), ("::1", 8000)}
                    and all(
                        listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) == socket.SOCK_STREAM
                        for listener in listeners
                    ),
                    "BROWSER_LISTENER_HANDOFF_INVALID",
                )
                for listener in listeners:
                    listener.listen(128)
                configuration = uvicorn.Config(
                    "conceptflowai.api.app:create_app",
                    factory=True,
                    host="127.0.0.1",
                    port=8000,
                    proxy_headers=False,
                    access_log=False,
                    log_config=None,
                    log_level="critical",
                )
                uvicorn.Server(configuration).run(sockets=listeners)
            finally:
                for listener in listeners:
                    listener.close()
        else:
            raise SystemExit(worker_main(role))
    except (KeyboardInterrupt, SystemExit) as error:
        code = error.code if isinstance(error, SystemExit) else 0
        write_private(log, {"role": role, "state": "stopped" if code in (None, 0) else "failed"})
        return 0 if code in (None, 0) else 1
    except BaseException:
        write_private(log, {"role": role, "state": "failed", "code": "BROWSER_CHILD_FAILED"})
        return 1
    write_private(log, {"role": role, "state": "stopped"})
    return 0


def plan(transport: str = "relay") -> dict[str, Any]:
    require(transport in {"relay", "published"}, "BROWSER_TRANSPORT_INVALID")
    return {
        "mode": "plan-only-no-docker-or-process-starts",
        "profile": "browser-acceptance-only",
        "origin": ORIGIN,
        "api_bind": ["127.0.0.1:8000", "[::1]:8000"],
        "transport": transport,
        "backing_ports": "host 127.0.0.1 held sockets; ZERO Docker publications"
        if transport == "relay"
        else "Docker publications on 127.0.0.1 ephemeral ports only",
        "resources": (
            "four UUID-owned containers, three volumes; PostgreSQL network=none; "
            "remaining containers share its exact namespace"
        )
        if transport == "relay"
        else "three UUID-owned containers, three volumes, internal bridge",
        "source": "independently hashed frozen checkpoint at the required migration head",
        "processes": [*PROCESS_ROLES, "relay"] if transport == "relay" else list(PROCESS_ROLES),
        "no_workers": ["connections", "planning", "mail", "purge"],
        "identity": "existing authorized demo Keycloak, no configuration changes",
        "default_transport": "relay; local Unix Docker endpoint, no published Docker ports",
        "published_optional": "--transport published requires local Desktop Engine>=28",
        "development_access": "unchanged; scheduler/source/purge setup approvals remain separate",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", choices=("plan", "start", "status", "stop", "_child"), default="plan"
    )
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--assets-root", type=Path, default=ROOT / "apps/web/dist")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--run-id")
    parser.add_argument("--role", choices=CHILD_ROLES)
    parser.add_argument("--listen-fds", default="")
    parser.add_argument("--transport", choices=("relay", "published"), default="relay")
    args = parser.parse_args(argv)
    try:
        if args.action == "plan":
            result = plan(args.transport)
        elif args.action == "start":
            require(args.source_root is not None, "BROWSER_APPROVED_SOURCE_REQUIRED")
            result = start(args.source_root, args.assets_root, args.transport)
        else:
            require(args.state_dir is not None, "BROWSER_STATE_REQUIRED")
            if args.action == "_child":
                require(
                    args.role is not None and args.run_id is not None, "BROWSER_CHILD_SCOPE_INVALID"
                )
                require(
                    not args.listen_fds or re.fullmatch(r"[0-9]+(?:,[0-9]+){1,2}", args.listen_fds),
                    "BROWSER_LISTENER_HANDOFF_INVALID",
                )
                return child(
                    args.role,
                    args.run_id,
                    args.state_dir,
                    tuple(int(value) for value in args.listen_fds.split(",") if value),
                )
            if args.action == "stop":
                result = stop(args.state_dir)
            else:
                private = state_directory(args.state_dir)
                state = read_private(private / "state.json")
                result = {
                    key: state.get(key)
                    for key in (
                        "run_id",
                        "status",
                        "origin",
                        "migration_head",
                        "source_sha256",
                        "assets_sha256",
                        "code",
                        "remaining_resources",
                        "remaining_processes",
                    )
                }
                result["processes"] = [
                    {
                        "role": record["role"],
                        "owned_running": process_owned(record, state["run_id"], private),
                    }
                    for record in state.get("processes", [])
                ]
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get("status") not in {"failed", "cleanup_incomplete"} else 1
    except (FixtureError, isolated.HarnessError) as error:
        print(json.dumps({"status": "failed", "code": str(error)}))
        return 1
    except (Exception, KeyboardInterrupt):
        print(json.dumps({"status": "failed", "code": "BROWSER_FIXTURE_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
