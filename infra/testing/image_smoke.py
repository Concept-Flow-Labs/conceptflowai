"""Prepare a network-free final-image smoke; container launch stays operator-owned.

Default execution prints a plan only. --prepare fingerprints public build inputs.
The same public file can be passed as python -c source with --inside in a fresh,
restricted, network=none container. Only its public manifest travels over stdin.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import logging
import os
import platform
import re
import socket
import stat
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2] if "__file__" in globals() else None
FORMAT = "conceptflowai-final-image-smoke-v1"
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_STATIC_BYTES = 10 * 1024 * 1024
EXPECTED_UID = 10001
MAX_REPORT_BYTES = 1024 * 1024
EXPECTED_KERNELS = frozenset(
    {
        "file.read_csv@1.0.0",
        "file.read_xlsx@1.0.0",
        "table.aggregate@1.0.0",
        "table.aggregate@1.1.0",
        "table.filter@1.0.0",
        "report.render_pdf@1.0.0",
        "artifact.output@1.0.0",
    }
)
INSIDE_FAILURE_CODES = frozenset(
    {
        "SMOKE_ARGUMENTS_INVALID",
        "SMOKE_ASSET_FAILED",
        "SMOKE_CONTAINER_ISOLATION_INVALID",
        "SMOKE_NO_NEW_PRIVILEGES_INVALID",
        "SMOKE_CAPABILITIES_INVALID",
        "SMOKE_ROOT_NOT_READ_ONLY",
        "SMOKE_NETWORK_NAMESPACE_INVALID",
        "SMOKE_CONTRACTS_CHANGED",
        "SMOKE_CREDENTIAL_ENVIRONMENT_PRESENT",
        "SMOKE_DEEP_ROUTE_FAILED",
        "SMOKE_DISABLED_CAPABILITIES_FAILED",
        "SMOKE_FAILED",
        "SMOKE_FILES_MISSING",
        "SMOKE_FILE_INVALID",
        "SMOKE_FILE_LIMIT",
        "SMOKE_HTTP_BODY_LIMIT",
        "SMOKE_INSTALLED_DEPENDENCY_CHANGED",
        "SMOKE_INSTALLED_SOURCE_CHANGED",
        "SMOKE_KERNEL_INVALID",
        "SMOKE_LIVENESS_FAILED",
        "SMOKE_MANIFEST_INVALID",
        "SMOKE_MANIFEST_LIMIT",
        "SMOKE_MANIFEST_PATH_INVALID",
        "SMOKE_MIGRATIONS_CHANGED",
        "SMOKE_MISSING_ASSET_FAILED",
        "SMOKE_NOTICE_MEDIA_TYPE_FAILED",
        "SMOKE_PACKAGED_VERSION_CHANGED",
        "SMOKE_READINESS_MUST_BE_UNAVAILABLE",
        "SMOKE_ROOT_REDIRECT_FAILED",
        "SMOKE_SECURITY_HEADERS_FAILED",
        "SMOKE_SERVER_DID_NOT_STOP",
        "SMOKE_SERVER_FAILED",
        "SMOKE_SERVER_START_FAILED",
        "SMOKE_STATIC_CHANGED",
        "SMOKE_UID_INVALID",
        "SMOKE_UNAUTHENTICATED_ACCESS_FAILED",
    }
)
FORBIDDEN_ENVIRONMENT = {
    "DATABASE_URL",
    "MIGRATION_DATABASE_URL",
    "REDIS_URL",
    "OIDC_CLIENT_SECRET",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "PLANNING_PROVIDERS",
    "DELIVERY_PROVIDERS",
    "CONNECTION_PROVIDERS",
}


class SmokeError(RuntimeError):
    """Fixed codes only; never print private values, HTTP bodies or exceptions."""


def failure_diagnostic(error: BaseException) -> dict[str, Any]:
    frame = error.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    filename, function, line = "unknown", "unknown", 0
    if frame is not None:
        filename = frame.tb_frame.f_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
        filename = "image_smoke.py" if filename == "<string>" else filename
        function = frame.tb_frame.f_code.co_name
        line = frame.tb_lineno
    result = {
        "kind": type(error).__name__,
        "origin": {"file": filename, "function": function, "line": line},
    }
    return (
        result
        if valid_diagnostic(result)
        else {"kind": "Exception", "origin": {"file": "unknown", "function": "unknown", "line": 0}}
    )


def valid_diagnostic(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"kind", "origin"}:
        return False
    origin = value.get("origin")
    return bool(
        isinstance(value["kind"], str)
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", value["kind"])
        and isinstance(origin, dict)
        and set(origin) == {"file", "function", "line"}
        and isinstance(origin["file"], str)
        and (
            origin["file"] == "unknown"
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}\.py", origin["file"])
        )
        and isinstance(origin["function"], str)
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", origin["function"])
        and type(origin["line"]) is int
        and 0 <= origin["line"] <= 1_000_000
    )


def require(condition: object, code: str) -> None:
    if not condition:
        raise SmokeError(code)


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(file: Path) -> str:
    require(file.is_file() and not file.is_symlink(), "SMOKE_FILE_INVALID")
    return hashlib.sha256(file.read_bytes()).hexdigest()


def file_map(
    root: Path, *, maximum: int = 1000, ignore_python_caches: bool = False
) -> dict[str, str]:
    result = {}
    total = 0
    for file in sorted(root.rglob("*")):
        relative = file.relative_to(root)
        if ignore_python_caches and "__pycache__" in relative.parts:
            continue
        require(
            not any((root / item).is_symlink() for item in (relative, *relative.parents)),
            "SMOKE_FILE_INVALID",
        )
        require(file.is_dir() or file.is_file(), "SMOKE_FILE_INVALID")
        if file.is_dir():
            continue
        require(not any(part.startswith(".") for part in relative.parts), "SMOKE_FILE_INVALID")
        require(file.stat().st_size <= MAX_STATIC_BYTES, "SMOKE_FILE_LIMIT")
        total += file.stat().st_size
        require(total <= 32 * 1024 * 1024, "SMOKE_FILE_LIMIT")
        result[relative.as_posix()] = digest(file)
        require(len(result) <= maximum, "SMOKE_FILE_LIMIT")
    require(result, "SMOKE_FILES_MISSING")
    return result


def kernel_pins() -> dict[str, Any]:
    from conceptflowai.nodes.registry import installed_kernel, verify_current_installation

    kernel = installed_kernel()
    verify_current_installation(kernel)
    result = {
        f"{key[0]}@{key[1]}": {
            "implementation_digest": value.implementation_digest,
            "asset_digests": value.asset_digests,
        }
        for key, value in kernel.installed_implementations().items()
    }
    require(set(result) == EXPECTED_KERNELS, "SMOKE_KERNEL_INVALID")
    return result


def prepare_manifest(root: Path) -> dict[str, Any]:
    from alembic.script import ScriptDirectory

    from conceptflowai.api.health import REQUIRED_SCHEMA_REVISION

    root = root.resolve()
    heads = ScriptDirectory(str(root / "migrations")).get_heads()
    require(heads == [REQUIRED_SCHEMA_REVISION], "SMOKE_SCHEMA_HEAD_INVALID")
    static = file_map(root / "apps/web/dist", maximum=256)
    require(
        "index.html" in static
        and "assets/THIRD_PARTY_NOTICES.txt" in static
        and any(name.endswith(".js") for name in static)
        and any(name.endswith(".css") for name in static),
        "SMOKE_BUILD_MISSING",
    )
    require(
        sum((root / "apps/web/dist" / name).stat().st_size for name in static) <= MAX_STATIC_BYTES,
        "SMOKE_STATIC_LIMIT",
    )
    dockerfile = (root / "infra/images/api.Dockerfile").read_text()
    python_image = re.findall(r"^FROM python:([0-9.]+)-slim-bookworm$", dockerfile, re.MULTILINE)
    require(len(python_image) == 1, "SMOKE_PYTHON_IMAGE_INVALID")
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((root / "uv.lock").read_text())
    result = {
        "format": FORMAT,
        "application_version": project["version"],
        "python_version": python_image[0],
        "schema_revision": REQUIRED_SCHEMA_REVISION,
        "source": file_map(root / "src/conceptflowai", ignore_python_caches=True),
        "migrations": file_map(root / "migrations", ignore_python_caches=True),
        "static": static,
        "contracts": {
            "workflow.schema.json": digest(root / "packages/workflow-schema/workflow.schema.json"),
            "manifests.json": digest(root / "packages/node-manifests/manifests.json"),
        },
        "kernel_pins": kernel_pins(),
        "locked_packages": {package["name"]: package["version"] for package in lock["package"]},
        "uv_lock_sha256": digest(root / "uv.lock"),
        "pnpm_lock_sha256": digest(root / "pnpm-lock.yaml"),
    }
    validate_manifest(result)
    return result


def validate_manifest(value: object) -> dict[str, Any]:
    require(isinstance(value, dict), "SMOKE_MANIFEST_INVALID")
    assert isinstance(value, dict)
    require(
        set(value)
        == {
            "format",
            "application_version",
            "python_version",
            "schema_revision",
            "source",
            "migrations",
            "static",
            "contracts",
            "kernel_pins",
            "locked_packages",
            "uv_lock_sha256",
            "pnpm_lock_sha256",
        }
        and value["format"] == FORMAT,
        "SMOKE_MANIFEST_INVALID",
    )
    require(len(canonical(value)) <= MAX_MANIFEST_BYTES, "SMOKE_MANIFEST_LIMIT")
    for name in ("source", "migrations", "static", "contracts"):
        mapping = value[name]
        require(isinstance(mapping, dict) and 1 <= len(mapping) <= 1000, "SMOKE_MANIFEST_INVALID")
        for relative, checksum in mapping.items():
            require(
                isinstance(relative, str)
                and 1 <= len(relative) <= 300
                and PurePosixPath(relative).as_posix() == relative
                and not PurePosixPath(relative).is_absolute()
                and all(
                    part not in {"", ".", ".."} and not part.startswith(".")
                    for part in relative.split("/")
                )
                and "\\" not in relative
                and not any(ord(char) < 32 for char in relative)
                and isinstance(checksum, str)
                and re.fullmatch(r"[0-9a-f]{64}", checksum),
                "SMOKE_MANIFEST_PATH_INVALID",
            )
    for field in ("uv_lock_sha256", "pnpm_lock_sha256"):
        require(re.fullmatch(r"[0-9a-f]{64}", value[field] or ""), "SMOKE_MANIFEST_INVALID")
    require(
        isinstance(value["kernel_pins"], dict)
        and set(value["kernel_pins"]) == EXPECTED_KERNELS
        and isinstance(value["locked_packages"], dict)
        and 1 <= len(value["locked_packages"]) <= 2000,
        "SMOKE_MANIFEST_INVALID",
    )
    return value


def write_private_manifest(target: Path, value: dict[str, Any]) -> None:
    require(
        target.is_absolute()
        and target.parent == target.parent.resolve()
        and target.parent.stat().st_uid == os.getuid()
        and stat.S_IMODE(target.parent.stat().st_mode) == 0o700,
        "SMOKE_EVIDENCE_DIRECTORY_INVALID",
    )
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(canonical(value) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(target.parent)


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read_private_manifest(source: Path) -> dict[str, Any]:
    require(
        source.is_absolute()
        and source.parent == source.parent.resolve()
        and source.parent.stat().st_uid == os.getuid()
        and stat.S_IMODE(source.parent.stat().st_mode) == 0o700,
        "SMOKE_EVIDENCE_DIRECTORY_INVALID",
    )
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_size <= MAX_MANIFEST_BYTES,
            "SMOKE_MANIFEST_FILE_INVALID",
        )
        return validate_manifest(json.loads(stream.read(MAX_MANIFEST_BYTES + 1)))


def update_evidence(target: Path, value: dict[str, Any]) -> None:
    temporary = target.with_name("." + target.name + "." + uuid4().hex)
    try:
        write_private_manifest(temporary, value)
        os.replace(temporary, target)
        sync_directory(target.parent)
    finally:
        temporary.unlink(missing_ok=True)


def verify_container_boundary(
    uid: int,
    gid: int,
    status: str,
    read_only: bool,
    interfaces: set[str],
    environment: set[str],
    *,
    network_directory: Path = Path("/sys/class/net"),
) -> None:
    environment = {name.upper() for name in environment}
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    require(uid == gid == EXPECTED_UID, "SMOKE_UID_INVALID")
    require(fields.get("NoNewPrivs", "").strip() == "1", "SMOKE_NO_NEW_PRIVILEGES_INVALID")
    require(
        int(fields.get("CapEff", "-1").strip(), 16) == 0
        and int(fields.get("CapBnd", "-1").strip(), 16) == 0,
        "SMOKE_CAPABILITIES_INVALID",
    )
    require(read_only, "SMOKE_ROOT_NOT_READ_ONLY")
    require(
        "lo" in interfaces and interfaces <= {"lo", "tunl0", "ip6tnl0"},
        "SMOKE_NETWORK_NAMESPACE_INVALID",
    )
    # Linux may create these inert fallback tunnels even in a network=none namespace.
    # ARPHRD_TUNNEL/TUNNEL6 and IFF_NOARP are Linux UAPI constants, not extra networks.
    for name in interfaces - {"lo"}:
        directory = network_directory / name
        require(
            (directory / "type").read_text().strip() == {"tunl0": "768", "ip6tnl0": "769"}[name]
            and int((directory / "flags").read_text().strip(), 16) == 0x80
            and (directory / "operstate").read_text().strip() == "down",
            "SMOKE_NETWORK_NAMESPACE_INVALID",
        )
    require(
        not environment.intersection(FORBIDDEN_ENVIRONMENT)
        and not any(
            name.endswith(
                (
                    "_DATABASE_URL",
                    "_API_KEY",
                    "_ACCESS_TOKEN",
                    "_CLIENT_SECRET",
                    "_PASSWORD",
                    "_SECRET",
                    "_SECRET_KEY",
                    "_CREDENTIAL",
                )
            )
            or name.startswith("OBJECT_STORE_")
            for name in environment
        ),
        "SMOKE_CREDENTIAL_ENVIRONMENT_PRESENT",
    )


def verify_inventory(
    root: Path,
    expected: dict[str, str],
    code: str,
    *,
    maximum: int = 1000,
    ignore_python_caches: bool = False,
) -> None:
    require(
        file_map(root, maximum=maximum, ignore_python_caches=ignore_python_caches) == expected,
        code,
    )


class UnavailableProbe:
    async def database(self) -> None:
        raise ConnectionError

    async def redis(self) -> None:
        raise ConnectionError


def smoke_application(web: Path) -> Any:
    from pydantic import SecretStr

    from conceptflowai.api.app import create_app
    from conceptflowai.config import Settings

    configuration = Settings(
        _env_file=None,
        app_env="test",
        web_assets_directory=web,
        database_url=SecretStr("postgresql://smoke:smoke@127.0.0.1/smoke"),
        redis_url=SecretStr("redis://127.0.0.1:6379/0"),
        dependency_timeout_seconds=0.1,
        artifacts_enabled=False,
        report_nodes_enabled=False,
        schedules_enabled=False,
        connections_enabled=False,
        planning_enabled=False,
        delivery_enabled=False,
        workspace_deletion_requests_enabled=False,
        planning_providers=[],
        openai_api_key=None,
        connection_providers=[],
        delivery_providers=[],
        oidc_issuer_url=None,
        oidc_client_id=None,
        oidc_client_secret=None,
    )
    return create_app(configuration, UnavailableProbe())


def http_checks(application: Any, static: dict[str, str]) -> dict[str, Any]:
    import uvicorn

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: Any, **kwargs: Any) -> None:
            return None

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server = None
    thread = None
    failures: list[str] = []
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen(32)
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                application,
                host="127.0.0.1",
                port=0,
                access_log=False,
                proxy_headers=False,
                log_config=None,
                log_level="critical",
            )
        )

        def serve() -> None:
            try:
                assert server is not None
                server.run(sockets=[listener])
            except BaseException:
                failures.append("SMOKE_SERVER_FAILED")

        thread = threading.Thread(target=serve, name="image-smoke-http", daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while (
            not server.started
            and not failures
            and thread.is_alive()
            and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        require(server.started and not failures, "SMOKE_SERVER_START_FAILED")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

        def get(route: str) -> tuple[int, Any, bytes]:
            try:
                response = opener.open(origin + route, timeout=3)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                body = response.read(MAX_STATIC_BYTES + 1)
                require(len(body) <= MAX_STATIC_BYTES, "SMOKE_HTTP_BODY_LIMIT")
                return response.status, response.headers, body

        require(get("/health/live")[0] == 200, "SMOKE_LIVENESS_FAILED")
        require(get("/health/ready")[0] == 503, "SMOKE_READINESS_MUST_BE_UNAVAILABLE")
        status, headers, _ = get("/")
        require(status == 303 and headers.get("location") == "/app", "SMOKE_ROOT_REDIRECT_FAILED")
        for route in ("/app", "/app/workflows/smoke", "/app/runs/smoke"):
            status, headers, body = get(route)
            require(
                status == 200
                and hashlib.sha256(body).hexdigest() == static["index.html"]
                and headers.get("cache-control") == "no-store",
                "SMOKE_DEEP_ROUTE_FAILED",
            )
        for relative, checksum in static.items():
            route = (
                "/app/" + urllib.parse.quote(relative, safe="/")
                if relative != "index.html"
                else "/app"
            )
            status, headers, body = get(route)
            require(
                status == 200 and hashlib.sha256(body).hexdigest() == checksum, "SMOKE_ASSET_FAILED"
            )
            csp = headers.get("content-security-policy", "")
            require(
                headers.get("x-content-type-options") == "nosniff"
                and headers.get("referrer-policy") == "same-origin"
                and all(
                    part in csp
                    for part in ("script-src 'self'", "object-src 'none'", "frame-ancestors 'none'")
                ),
                "SMOKE_SECURITY_HEADERS_FAILED",
            )
            if relative.endswith(".txt"):
                require(
                    headers.get_content_type() == "text/plain", "SMOKE_NOTICE_MEDIA_TYPE_FAILED"
                )
        require(get("/app/assets/smoke-missing.js")[0] == 404, "SMOKE_MISSING_ASSET_FAILED")
        for route in ("/api/v1/auth/session", "/api/v1/workspaces"):
            require(get(route)[0] == 401, "SMOKE_UNAUTHENTICATED_ACCESS_FAILED")
        capabilities = json.loads(get("/api/v1/capabilities")[2])
        require(
            capabilities["executable_node_types"] == []
            and not capabilities["features"]["execution"]
            and not capabilities["features"]["ai_planning"]
            and not capabilities["features"]["live_email"],
            "SMOKE_DISABLED_CAPABILITIES_FAILED",
        )
        return {
            "static_files": len(static),
            "deep_routes": 3,
            "readiness_status": 503,
            "healthy_dependency_evidence": False,
            "external_provider_calls": 0,
        }
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)
        listener.close()
        require(thread is None or not thread.is_alive(), "SMOKE_SERVER_DID_NOT_STOP")


def inside(value: dict[str, Any]) -> dict[str, Any]:
    manifest = validate_manifest(value)
    verify_container_boundary(
        os.getuid(),
        os.getgid(),
        Path("/proc/self/status").read_text(),
        bool(os.statvfs("/").f_flag & os.ST_RDONLY),
        {
            line.split(":", 1)[0].strip()
            for line in Path("/proc/net/dev").read_text().splitlines()
            if ":" in line
        },
        set(os.environ),
    )
    logging.disable(logging.CRITICAL)
    from alembic.script import ScriptDirectory

    import conceptflowai
    from conceptflowai.api.health import REQUIRED_SCHEMA_REVISION

    installed = Path(conceptflowai.__file__).resolve().parent
    expected_source = manifest["source"] | {
        "_contracts/" + name: checksum for name, checksum in manifest["contracts"].items()
    }
    verify_inventory(
        installed, expected_source, "SMOKE_INSTALLED_SOURCE_CHANGED", ignore_python_caches=True
    )
    verify_inventory(installed / "_contracts", manifest["contracts"], "SMOKE_CONTRACTS_CHANGED")
    verify_inventory(
        Path("/app/migrations"),
        manifest["migrations"],
        "SMOKE_MIGRATIONS_CHANGED",
        ignore_python_caches=True,
    )
    verify_inventory(Path("/app/web"), manifest["static"], "SMOKE_STATIC_CHANGED", maximum=256)
    require(
        conceptflowai.__version__ == manifest["application_version"]
        and platform.python_version() == manifest["python_version"]
        and platform.system() == "Linux"
        and manifest["schema_revision"] == REQUIRED_SCHEMA_REVISION
        and ScriptDirectory("/app/migrations").get_heads() == [manifest["schema_revision"]]
        and digest(Path("/app/uv.lock")) == manifest["uv_lock_sha256"]
        and kernel_pins() == manifest["kernel_pins"],
        "SMOKE_PACKAGED_VERSION_CHANGED",
    )
    for module in (
        "runtime.worker",
        "artifacts.worker",
        "scheduling.worker",
        "planning.worker",
        "connections.worker",
        "delivery.worker",
        "operations.operator",
        "planning.live_evaluation",
    ):
        importlib.import_module("conceptflowai." + module)
    packages = []

    def normalize(value: str) -> str:
        return re.sub(r"[-_.]+", "-", value).lower()

    locked = {normalize(key): version for key, version in manifest["locked_packages"].items()}
    for distribution in importlib.metadata.distributions():
        metadata = distribution.metadata
        name = metadata["Name"]
        require(
            locked.get(normalize(name)) == distribution.version,
            "SMOKE_INSTALLED_DEPENDENCY_CHANGED",
        )
        packages.append(
            {
                "name": name,
                "version": distribution.version,
                "license_expression": metadata.get("License-Expression"),
                "license": metadata.get("License"),
                "license_classifiers": [
                    item
                    for item in metadata.get_all("Classifier", [])
                    if item.startswith("License ::")
                ],
                "license_files": metadata.get_all("License-File", []),
            }
        )
    return {
        "format": FORMAT,
        "status": "passed",
        "uid": os.getuid(),
        "gid": os.getgid(),
        "python": platform.python_version(),
        "schema_revision": REQUIRED_SCHEMA_REVISION,
        "manifest_sha256": hashlib.sha256(canonical(manifest)).hexdigest(),
        "kernel_pins": manifest["kernel_pins"],
        "http": http_checks(smoke_application(Path("/app/web")), manifest["static"]),
        "installed_packages": sorted(packages, key=lambda item: item["name"].lower()),
        "sbom_signed": False,
        "image_vulnerability_scan": False,
    }


def start_attached(fixture: Any, container: Any, manifest: dict[str, Any]) -> tuple[int, bytes]:
    """Retain only bounded stdout when the exact owned probe exits unsuccessfully."""
    require(
        re.fullmatch(r"[0-9a-f]{64}", container.identifier) and fixture.owned(container),
        "SMOKE_CONTAINER_OWNERSHIP_FAILED",
    )
    remaining = min(35.0, fixture.deadline - time.monotonic())
    require(remaining > 0, "SMOKE_START_TIMEOUT")
    try:
        result = subprocess.run(
            ["docker", "container", "start", "--attach", "--interactive", container.identifier],
            input=canonical(manifest) + b"\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=remaining,
            check=False,
            env=fixture.environment,
        )
    except subprocess.TimeoutExpired:
        raise SmokeError("SMOKE_START_TIMEOUT") from None
    except (OSError, subprocess.SubprocessError):
        raise SmokeError("SMOKE_DOCKER_START_FAILED") from None
    require(len(result.stdout) <= MAX_REPORT_BYTES, "SMOKE_REPORT_LIMIT")
    return result.returncode, result.stdout


def execute(image_id: str, manifest_file: Path, evidence_file: Path) -> dict[str, Any]:
    from conceptflowai.operations import restore_drill as native

    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id), "SMOKE_EXACT_IMAGE_ID_REQUIRED")
    require(ROOT is not None, "SMOKE_HOST_SOURCE_REQUIRED")
    assert ROOT is not None
    manifest = read_private_manifest(manifest_file)
    require(
        canonical(manifest) == canonical(prepare_manifest(ROOT)), "SMOKE_PREPARED_INPUTS_CHANGED"
    )
    helper = Path(__file__).read_text()
    identifier = uuid4().hex
    evidence: dict[str, Any] = {
        "format": FORMAT,
        "status": "preparing",
        "run_id": identifier,
        "image_id": image_id,
        "manifest_sha256": hashlib.sha256(canonical(manifest)).hexdigest(),
        "helper_sha256": hashlib.sha256(helper.encode()).hexdigest(),
        "container_name": f"cfa-restore-{identifier}-image-smoke",
        "resources_removed": False,
        "healthy_dependency_evidence": False,
        "external_provider_calls": 0,
    }
    write_private_manifest(evidence_file, evidence)
    fixture = native._DockerFixture(identifier, time.monotonic() + 120)
    try:
        endpoint = (
            fixture.environment.get("DOCKER_HOST")
            if not fixture.environment.get("DOCKER_CONTEXT")
            else None
        )
        endpoint = endpoint or fixture.command(
            ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        )
        require(
            isinstance(endpoint, str)
            and endpoint.startswith("unix:///")
            and not any(character in endpoint for character in "\n\r\0"),
            "SMOKE_LOCAL_DOCKER_REQUIRED",
        )
        assert endpoint is not None
        fixture.environment.pop("DOCKER_CONTEXT", None)
        fixture.environment["DOCKER_HOST"] = endpoint
        raw = fixture.command(
            [
                "image",
                "inspect",
                "--format",
                '{"Id":{{json .Id}},"Config":{"User":{{json .Config.User}}}}',
                image_id,
            ]
        )
        image = json.loads(raw or "null")
        require(
            isinstance(image, dict)
            and image.get("Id") == image_id
            and image.get("Config", {}).get("User") == "10001:10001",
            "SMOKE_IMAGE_USER_INVALID",
        )
        command = ["-B", "-c", helper, "--inside"]
        container = fixture.container(
            "image-smoke",
            image_id,
            [
                "--network=none",
                "--user=10001:10001",
                "--read-only",
                "--interactive",
                "--tmpfs=/tmp:rw,nosuid,noexec,size=16m",
                "--entrypoint=/app/.venv/bin/python",
            ],
            command,
        )
        evidence["container_id"] = container.identifier
        update_evidence(evidence_file, evidence)
        require(fixture.owned(container), "SMOKE_CONTAINER_OWNERSHIP_FAILED")
        raw = fixture.inspect(
            container,
            (
                '{"Id":{{json .Id}},"Image":{{json .Image}},'
                '"Config":{"User":{{json .Config.User}},"Cmd":{{json .Config.Cmd}}},'
                '"HostConfig":{{json .HostConfig}},"Mounts":{{json .Mounts}}}'
            ),
        )
        document = json.loads(raw or "null")
        require(isinstance(document, dict), "SMOKE_CONTAINER_INSPECTION_FAILED")
        host = document.get("HostConfig", {})
        require(
            document.get("Id") == container.identifier
            and document.get("Image") == image_id
            and document.get("Config", {}).get("User") == "10001:10001"
            and document.get("Config", {}).get("Cmd") == command
            and host.get("NetworkMode") == "none"
            and host.get("ReadonlyRootfs") is True
            and "ALL" in (host.get("CapDrop") or [])
            and not host.get("CapAdd")
            and any(
                value in {"no-new-privileges", "no-new-privileges:true"}
                for value in host.get("SecurityOpt", [])
            )
            and not host.get("Privileged")
            and not host.get("PortBindings")
            and not host.get("PublishAllPorts")
            and not host.get("Binds")
            and all(
                mount.get("Type") == "tmpfs"
                and mount.get("Destination") == "/tmp"
                and mount.get("RW") is True
                for mount in document.get("Mounts", [])
            )
            and host.get("Tmpfs") == {"/tmp": "rw,nosuid,noexec,size=16m"},
            "SMOKE_CONTAINER_ISOLATION_INVALID",
        )
        start_status, output = start_attached(fixture, container, manifest)
        evidence["docker_start_exit_code"] = start_status
        state = fixture.state(container)
        evidence["container_state"] = {
            key: state.get(key) for key in ("Running", "ExitCode", "OOMKilled", "Dead")
        }
        try:
            report = json.loads(output)
        except (ValueError, UnicodeError):
            raise SmokeError("SMOKE_IMAGE_REPORT_INVALID") from None
        if isinstance(report, dict) and report.get("status") == "failed":
            require(
                set(report)
                in ({"format", "status", "code"}, {"format", "status", "code", "diagnostic"})
                and report.get("format") == FORMAT
                and report.get("code") in INSIDE_FAILURE_CODES
                and ("diagnostic" not in report or valid_diagnostic(report["diagnostic"])),
                "SMOKE_IMAGE_REPORT_INVALID",
            )
            evidence["report"] = report
            raise SmokeError(report["code"])
        require(
            isinstance(report, dict)
            and report.get("format") == FORMAT
            and report.get("status") == "passed"
            and report.get("uid") == report.get("gid") == EXPECTED_UID
            and report.get("manifest_sha256") == evidence["manifest_sha256"]
            and report.get("schema_revision") == manifest["schema_revision"]
            and report.get("kernel_pins") == manifest["kernel_pins"]
            and isinstance(report.get("installed_packages"), list)
            and 1 <= len(report["installed_packages"]) <= 2000
            and report.get("http", {}).get("healthy_dependency_evidence") is False
            and report.get("http", {}).get("external_provider_calls") == 0,
            "SMOKE_IMAGE_REPORT_INVALID",
        )
        require(
            start_status == 0
            and state.get("Running") is False
            and state.get("ExitCode") == 0
            and state.get("OOMKilled") is False
            and state.get("Dead") is False,
            "SMOKE_CONTAINER_EXIT_INVALID",
        )
        evidence.update(status="passed", report=report)
    except BaseException as error:
        code = str(error) if isinstance(error, SmokeError) else "SMOKE_EXECUTION_FAILED"
        if isinstance(error, native.NativeRestoreError) and re.fullmatch(
            r"NATIVE_[A-Z_]{1,80}", error.code
        ):
            code = error.code
        evidence.update(
            status="failed",
            code=code,
        )
        if not isinstance(error, SmokeError):
            evidence["diagnostic"] = failure_diagnostic(error)
    finally:
        try:
            evidence["resources_removed"] = fixture.cleanup()
        except BaseException:
            evidence["resources_removed"] = False
        if not evidence["resources_removed"]:
            evidence.update(status="failed", code="SMOKE_CLEANUP_INCOMPLETE")
        update_evidence(evidence_file, evidence)
    return {
        "format": FORMAT,
        "status": evidence["status"],
        "run_id": identifier,
        "resources_removed": evidence["resources_removed"],
        "code": evidence.get("code"),
        "manifest_sha256": evidence["manifest_sha256"],
    }


def plan() -> dict[str, Any]:
    return {
        "mode": "plan-only-no-docker-or-network",
        "format": FORMAT,
        "prepare": "--prepare --output NEW_ABSOLUTE_PRIVATE_MANIFEST.json",
        "execute": (
            "--execute --image-id sha256:REVIEWED --manifest PRIVATE_MANIFEST.json "
            "--output NEW_PRIVATE_EVIDENCE.json"
        ),
        "container": {
            "image": "explicit reviewed sha256 ID; no pull/build/tag replacement",
            "ownership": (
                "new UUID name/labels; verify exact ID and recorded ownership before start/remove"
            ),
            "flags": [
                "--network=none",
                "--read-only",
                "--user=10001:10001",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--restart=no",
                "--log-driver=none",
                "--pids-limit=128",
                "--memory=512m",
                "--memory-swap=512m",
                "--cpus=1",
            ],
            "published_ports": 0,
            "mounts": 0,
            "environment_files": 0,
            "entrypoint": "/app/.venv/bin/python -B -c HASH_PINNED_PUBLIC_HELPER --inside",
            "input": "public expected manifest on stdin",
            "stdout": "bounded metadata-only JSON evidence",
            "deadline_seconds": 120,
        },
        "scope": "real internal loopback Uvicorn HTTP; no app data/providers/workers",
        "readiness": "503 expected; healthy database/Redis/storage acceptance remains separate",
        "cleanup": (
            "existing native restore fixture records before create, "
            "removes only exact owned container, verifies absence"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare", action="store_true")
    modes.add_argument("--inside", action="store_true")
    modes.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--image-id")
    args = parser.parse_args(argv)
    try:
        if args.prepare:
            require(
                ROOT is not None
                and args.output is not None
                and args.manifest is None
                and args.image_id is None,
                "SMOKE_OUTPUT_REQUIRED",
            )
            assert ROOT is not None and args.output is not None
            value = prepare_manifest(ROOT)
            write_private_manifest(args.output, value)
            result = {
                "status": "prepared",
                "manifest_sha256": hashlib.sha256(canonical(value)).hexdigest(),
            }
        elif args.execute:
            require(
                args.output is not None and args.manifest is not None and args.image_id is not None,
                "SMOKE_EXECUTION_ARGUMENTS_REQUIRED",
            )
            result = execute(args.image_id, args.manifest, args.output)
        elif args.inside:
            require(
                args.output is None and args.manifest is None and args.image_id is None,
                "SMOKE_ARGUMENTS_INVALID",
            )
            raw = sys.stdin.buffer.read(MAX_MANIFEST_BYTES + 1)
            require(len(raw) <= MAX_MANIFEST_BYTES, "SMOKE_MANIFEST_LIMIT")
            result = inside(validate_manifest(json.loads(raw)))
        else:
            require(
                args.output is None and args.manifest is None and args.image_id is None,
                "SMOKE_ARGUMENTS_INVALID",
            )
            result = plan()
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0 if result.get("status") != "failed" else 1
    except BaseException as error:
        code = str(error) if isinstance(error, SmokeError) else "SMOKE_FAILED"
        report: dict[str, Any] = {"format": FORMAT, "status": "failed", "code": code}
        if not isinstance(error, SmokeError):
            report["diagnostic"] = failure_diagnostic(error)
        print(json.dumps(report))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
