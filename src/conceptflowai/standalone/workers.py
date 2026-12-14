"""Curated native worker entry point; no Redis, Docker, dotenv or privileged URL."""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import re
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import UUID

import psutil
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.artifacts.storage import S3Storage, StorageError
from conceptflowai.db import create_database_engine
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.standalone.state import (
    StandaloneError,
    private_directory,
    read_json,
    write_private,
)

if TYPE_CHECKING:
    from conceptflowai.standalone.storage import LocalStorage

ROLES = frozenset(
    {
        "api",
        "artifact",
        "runtime",
        "scheduler",
        "planning",
        "delivery",
        "connections",
        "connectors",
        "sandbox",
    }
)
PROFILE_FORMAT = "conceptflowai-native-role-v1"
RECORD_FORMAT = "conceptflowai-native-worker-v1"


@dataclass(frozen=True)
class WorkerProfile:
    role: str
    installation_id: UUID
    parent_pid: int
    home: Path
    settings: dict[str, Any] = field(repr=False)
    local_auth: dict[str, Any] | None = field(default=None, repr=False)
    listen_port: int | None = None

    @classmethod
    def load(cls, path: Path) -> WorkerProfile:
        try:
            if not path.is_absolute() or path != path.resolve():
                raise ValueError
            private_directory(path.parent)
            raw = read_json(path)
            required = {"format", "role", "installation_id", "parent_pid", "home", "settings"}
            if (
                set(raw) - {"local_auth", "listen_port"} != required
                or raw["format"] != PROFILE_FORMAT
                or raw["role"] not in ROLES
                or not isinstance(raw["settings"], dict)
            ):
                raise ValueError
            identity = UUID(raw["installation_id"])
            home = private_directory(Path(raw["home"]))
            if (
                str(identity) != raw["installation_id"]
                or path != home / "profiles" / (raw["role"] + ".json")
                or type(raw["parent_pid"]) is not int
                or raw["parent_pid"] < 2
                or raw["parent_pid"] != os.getppid()
            ):
                raise ValueError
            local = raw.get("local_auth")
            listen_port = raw.get("listen_port")
            if "listen_port" in raw and (
                raw["role"] != "api"
                or type(listen_port) is not int
                or not 1024 <= listen_port <= 65535
            ):
                raise ValueError
            if raw["role"] == "api":
                if (
                    not isinstance(local, dict)
                    or set(local) != {"password_hash"}
                    or not isinstance(local["password_hash"], str)
                    or re.fullmatch(r"[0-9a-f]{64}", local["password_hash"]) is None
                ):
                    raise ValueError
            elif "local_auth" in raw:
                raise ValueError
            return cls(
                raw["role"], identity, raw["parent_pid"], home, raw["settings"], local, listen_port
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            raise StandaloneError("STANDALONE_WORKER_PROFILE_INVALID") from None


class WorkerControl:
    def __init__(self, profile: WorkerProfile, stopping: threading.Event | None = None) -> None:
        self.profile = profile
        self.stopping = stopping or threading.Event()
        self.created = psutil.Process().create_time()
        self._on_stop: Callable[[], None] | None = None
        self._ready = False

    def ready(self) -> None:
        private_directory(self.profile.home / "run", create=True)
        self._ready = True
        self._record(True)

    def _record(self, ready: bool) -> None:
        write_private(
            self.profile.home / "run" / (self.profile.role + ".json"),
            {
                "format": RECORD_FORMAT,
                "installation_id": str(self.profile.installation_id),
                "role": self.profile.role,
                "pid": os.getpid(),
                "created": self.created,
                "ready": ready,
            },
        )

    def request_stop(self) -> None:
        self.stopping.set()
        if self._on_stop is not None:
            self._on_stop()

    @contextlib.contextmanager
    def watch_parent(self) -> Iterator[None]:
        def watch() -> None:
            while not self.stopping.wait(0.1):
                if os.getppid() != self.profile.parent_pid:
                    self.request_stop()
                    return

        thread = threading.Thread(target=watch, name="native-parent-watch", daemon=True)
        thread.start()
        try:
            yield
        finally:
            self.request_stop()
            thread.join(timeout=1)
            if self._ready:
                with contextlib.suppress(StandaloneError):
                    self._record(False)


def _environment() -> None:
    # Settings(_env_file=None) still considers ambient environment variables.
    # Retain only runtime infrastructure; provider/application configuration comes
    # exclusively from this process's private role profile.
    kept = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR"}
    }
    os.environ.clear()
    os.environ.update(kept | {"PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"})


def _loop(control: WorkerControl, tick: Callable[[], bool | int], interval: float) -> None:
    while not control.stopping.is_set():
        try:
            worked = tick()
        except (SQLAlchemyError, StorageError):
            print("STANDALONE_WORKER_DEPENDENCY_UNAVAILABLE", file=sys.stderr, flush=True)
            worked = False
        if not worked:
            control.stopping.wait(interval)


def _engine(url: Any) -> Engine:
    return create_database_engine(url.get_secret_value())


class _StoppingExecutor:
    """Propagate native supervisor shutdown through every executor boundary."""

    def __init__(self, executor: Any, stopping: threading.Event) -> None:
        self.executor, self.stopping = executor, stopping

    def run(
        self,
        kernel: Any,
        definition: dict[str, Any],
        node_id: str,
        inputs: dict[str, Any],
        context: NodeContext,
        **options: Any,
    ) -> Any:
        if self.stopping.is_set():
            raise KernelError("EXECUTION_CANCELLED")
        original_heartbeat = options["heartbeat"]
        options["heartbeat"] = lambda: not self.stopping.is_set() and original_heartbeat()
        original_cancelled = context.cancelled
        context = replace(context, cancelled=lambda: self.stopping.is_set() or original_cancelled())
        return self.executor.run(kernel, definition, node_id, inputs, context, **options)


def _listening_socket(listener: socket.socket) -> bool:
    try:
        return listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1
    except OSError as error:
        if error.errno not in {errno.ENOPROTOOPT, errno.EOPNOTSUPP}:
            return False
    # Darwin exposes SO_ACCEPTCONN but rejects getsockopt for it. Inspect only
    # this process's exact descriptor/address; do not alter the socket with
    # listen() or consume a pending connection to infer its listening state.
    try:
        address = tuple(listener.getsockname()[:2])
        return any(
            item.fd == listener.fileno()
            and item.family == listener.family
            and item.type == socket.SOCK_STREAM
            and tuple(item.laddr) == address
            and item.status == psutil.CONN_LISTEN
            for item in psutil.Process().net_connections(kind="tcp")
        )
    except (OSError, psutil.Error):
        return False


def _api(profile: WorkerProfile, control: WorkerControl, listen_fd: int | None) -> None:
    import uvicorn

    from conceptflowai.api.app import create_app
    from conceptflowai.db import verify_runtime_role
    from conceptflowai.standalone.auth import (
        LocalIdentityProvider,
        LocalLoginLimiter,
        local_auth_router,
    )
    from conceptflowai.standalone.health import NativeInfrastructureProbe
    from conceptflowai.standalone.profiles import NativeAPISettings

    settings = NativeAPISettings(_env_file=None, **profile.settings)
    assert profile.local_auth is not None
    provider = LocalIdentityProvider(
        settings.app_public_origin,
        profile.installation_id,
        password_hash=bytes.fromhex(profile.local_auth["password_hash"]),
    )
    limiter = LocalLoginLimiter()
    engine = _engine(settings.database_url)
    listener: socket.socket | None = None
    try:
        verify_runtime_role(engine)
        app = create_app(
            settings,
            probe=NativeInfrastructureProbe(settings),
            database_engine=engine,
            identity_provider=provider,
            login_limiter=limiter,
            deployment_profile="native_standalone",
        )
        app.include_router(local_auth_router(provider, limiter))

        @app.middleware("http")
        async def installation_header(request: Any, call_next: Any) -> Any:
            response = await call_next(request)
            response.headers["X-ConceptFlowAI-Installation"] = str(profile.installation_id)
            return response

        port = profile.listen_port or urlsplit(settings.app_public_origin).port or 80
        if listen_fd is not None:
            listener = socket.socket(fileno=listen_fd)
            if (
                listener.family not in {socket.AF_INET, socket.AF_INET6}
                or listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                or not _listening_socket(listener)
                or listener.getsockname()[0] not in {"127.0.0.1", "::1"}
                or listener.getsockname()[1] != port
            ):
                raise StandaloneError("STANDALONE_LISTENER_INVALID")
            listener.set_inheritable(False)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                proxy_headers=False,
                log_config=None,
                log_level="warning",
                access_log=True,
                timeout_graceful_shutdown=5,
            )
        )
        control._on_stop = lambda: setattr(server, "should_exit", True)
        control.ready()
        server.run(sockets=[listener] if listener is not None else None)
    finally:
        if listener is not None:
            listener.close()
        engine.dispose()


def _artifact(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.artifacts.configuration import storage_from_settings
    from conceptflowai.artifacts.repository import ArtifactJobs, verify_artifact_worker_role
    from conceptflowai.artifacts.worker import ArtifactWorker, CleanupCursor
    from conceptflowai.config import ArtifactWorkerSettings
    from conceptflowai.standalone.storage import LocalStorage

    settings = ArtifactWorkerSettings(_env_file=None, **profile.settings)
    engine = _engine(settings.artifact_database_url)
    storage: S3Storage | LocalStorage | None = None
    try:
        verify_artifact_worker_role(engine)
        active_storage = storage_from_settings(settings)
        storage = active_storage
        active_storage.check_ready()
        worker = ArtifactWorker(settings, ArtifactJobs(engine), active_storage)
        cursor: CleanupCursor | None = None
        last_cleanup = 0.0

        def tick() -> bool:
            nonlocal cursor, last_cleanup
            worked = worker.run_once()
            if (
                cursor is not None
                or time.monotonic() - last_cleanup >= settings.artifact_cleanup_interval_seconds
            ):
                cursor = worker.cleanup_once(cursor).next_cursor
                if isinstance(active_storage, LocalStorage):
                    active_storage.cleanup_pending()
                last_cleanup = time.monotonic()
            return worked

        control.ready()
        _loop(control, tick, settings.artifact_poll_seconds)
    finally:
        if storage is not None:
            storage.close()
        engine.dispose()


def _runtime(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.runtime.configuration import configured_kernel
    from conceptflowai.runtime.repository import RuntimeJobs, verify_runtime_worker_role
    from conceptflowai.runtime.worker import RuntimeWorker, runtime_pool
    from conceptflowai.standalone.profiles import NativeRuntimeSettings

    settings = NativeRuntimeSettings(_env_file=None, **profile.settings)
    engine = _engine(settings.runtime_database_url)
    try:
        verify_runtime_worker_role(engine)
        jobs = RuntimeJobs(engine)
        worker = RuntimeWorker(settings, jobs, configured_kernel(settings))
        worker.executor = _StoppingExecutor(worker.executor, control.stopping)
        last_reconcile = 0.0

        def tick() -> None:
            nonlocal last_reconcile
            if time.monotonic() - last_reconcile >= settings.runtime_reconcile_interval_seconds:
                jobs.reconcile()
                last_reconcile = time.monotonic()
            # Outbox messages are hints. SQL claim scans remain authoritative;
            # complete a bounded batch without publishing to a nonexistent Redis.
            for _ in range(100):
                wakeup = jobs.claim_outbox(settings.runtime_outbox_lease_seconds)
                if wakeup is None:
                    break
                jobs.complete_outbox(wakeup.id, wakeup.lease_token)

        with runtime_pool(worker) as execute:

            def poll() -> bool:
                tick()
                return execute()

            control.ready()
            _loop(control, poll, settings.runtime_poll_seconds)
    finally:
        engine.dispose()


def _scheduler(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.config import SchedulerWorkerSettings
    from conceptflowai.nodes.registry import installed_kernel
    from conceptflowai.scheduling.repository import verify_scheduler_worker_role
    from conceptflowai.triggers.worker import process_due_json_triggers

    settings = SchedulerWorkerSettings(_env_file=None, **profile.settings)
    if not settings.schedules_enabled:
        raise StandaloneError("STANDALONE_WORKER_DISABLED")
    engine = _engine(settings.scheduler_database_url)
    try:
        verify_scheduler_worker_role(engine)
        kernel = installed_kernel(
            settings.step_inline_json_max_bytes,
            python_image_digest=settings.sandbox_image_digest
            if settings.python_nodes_enabled
            else None,
            python_policy_version=settings.sandbox_policy_version,
            ai_node_model=settings.ai_node_model,
            ai_node_route=settings.ai_node_route,
            connector_broker_digest=settings.connector_broker_digest
            if settings.connectors_enabled
            else None,
        )

        def tick() -> int:
            return process_due_json_triggers(settings, engine, kernel)

        control.ready()
        _loop(control, tick, settings.scheduler_poll_seconds)
    finally:
        engine.dispose()


def _planning(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.config import PlanningWorkerSettings
    from conceptflowai.planning.repository import PlanningJobs, verify_planning_worker_role
    from conceptflowai.planning.worker import PlanningWorker

    settings = PlanningWorkerSettings(_env_file=None, **profile.settings)
    if not settings.planning_enabled:
        raise StandaloneError("STANDALONE_WORKER_DISABLED")
    engine = _engine(settings.planning_database_url)
    try:
        verify_planning_worker_role(engine)
        jobs = PlanningJobs(engine)
        worker = PlanningWorker(settings, jobs, stopping=control.stopping)

        def tick() -> bool:
            jobs.reap()
            jobs.purge_payloads()
            return worker.once()

        control.ready()
        _loop(control, tick, settings.planning_poll_seconds)
    finally:
        engine.dispose()


def _delivery(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.config import DeliveryWorkerSettings
    from conceptflowai.delivery.repository import DeliveryJobs, verify_delivery_worker_role
    from conceptflowai.delivery.worker import DeliveryWorker

    settings = DeliveryWorkerSettings(_env_file=None, **profile.settings)
    if not settings.delivery_enabled:
        raise StandaloneError("STANDALONE_WORKER_DISABLED")
    engine = _engine(settings.delivery_database_url)
    try:
        verify_delivery_worker_role(engine)
        jobs = DeliveryJobs(engine)
        worker = DeliveryWorker(settings, jobs, stopping=control.stopping)

        def tick() -> bool:
            jobs.reap()
            return worker.once()

        control.ready()
        _loop(control, tick, settings.delivery_poll_seconds)
    finally:
        engine.dispose()


def _connections(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.artifacts.configuration import storage_from_settings
    from conceptflowai.config import ConnectionWorkerSettings
    from conceptflowai.connections.repository import (
        ConnectionJobs,
        ImportLimits,
        _verify_connection_worker,
    )
    from conceptflowai.connections.worker import ConnectionWorker

    settings = ConnectionWorkerSettings(_env_file=None, **profile.settings)
    if not settings.connections_enabled:
        raise StandaloneError("STANDALONE_WORKER_DISABLED")
    engine = _engine(settings.connection_database_url)
    storage: S3Storage | LocalStorage | None = None
    try:
        _verify_connection_worker(engine)
        storage = storage_from_settings(settings)
        storage.check_ready()
        worker = ConnectionWorker(
            settings,
            ConnectionJobs(
                engine, ImportLimits(max_active_imports=settings.connection_max_active_imports)
            ),
            storage,
            stopping=control.stopping,
        )
        control.ready()
        _loop(control, worker.once, settings.connection_poll_seconds)
    finally:
        if storage is not None:
            storage.close()
        engine.dispose()


def _connector_role(engine: Engine) -> None:
    with engine.connect() as connection:
        allowed = connection.scalar(
            text("""
            SELECT current_user='conceptflowai_connector_worker'
                AND session_user=current_user AND r.rolcanlogin
                AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolinherit
                    OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication)
                AND NOT EXISTS (SELECT 1 FROM pg_auth_members m
                    WHERE m.member=r.oid OR m.roleid=r.oid)
            FROM pg_roles r WHERE r.rolname=current_user
        """)
        )
    if allowed is not True:
        raise StandaloneError("CONNECTOR_DATABASE_ROLE_INVALID")


def _serve(server: Any, control: WorkerControl) -> None:
    def serve() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        except Exception:
            # The controlling thread observes the stopped server and reports a
            # fixed error. Thread exception tracebacks could contain secrets.
            return

    thread = threading.Thread(
        target=serve,
        name="native-capability-server",
        daemon=True,
    )
    thread.start()
    try:
        while not control.stopping.wait(0.1):
            if not thread.is_alive():
                raise StandaloneError("STANDALONE_CAPABILITY_SERVER_STOPPED")
    finally:
        server.closing.set()
        server.shutdown()
        thread.join(timeout=2)


def _connectors(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.connectors.broker import BrokerSettings, ConnectorBroker, ConnectorServer
    from conceptflowai.connectors.oauth import OAuthService
    from conceptflowai.connectors.repository import ConnectorBrokerRepository
    from conceptflowai.connectors.transport import ConnectorHttpTransport
    from conceptflowai.connectors.vault import CredentialVault

    settings = BrokerSettings(_env_file=None, **profile.settings)
    if not settings.connectors_enabled:
        raise StandaloneError("STANDALONE_WORKER_DISABLED")
    engine = _engine(settings.connector_database_url)
    try:
        _connector_role(engine)
        authority = ConnectorBrokerRepository(engine)
        vault = CredentialVault(
            authority, settings.connector_vault_keys, settings.connector_vault_active_key
        )
        transport = ConnectorHttpTransport()
        oauth = OAuthService(vault, authority, transport, settings.connector_oauth_clients)
        broker = ConnectorBroker(
            authority,
            settings.connector_policies,
            vault=vault,
            oauth=oauth,
            credentials=settings.connector_secrets,
            transport=transport,
        )
        with ConnectorServer(settings.connector_socket_path, broker) as server:
            control.ready()
            _serve(server, control)
    finally:
        engine.dispose()


def _sandbox(profile: WorkerProfile, control: WorkerControl) -> None:
    from conceptflowai.standalone.sandbox import NativeRunner, NativeSandboxServer

    values = profile.settings
    if (
        set(values) != {"state_directory", "socket_path", "package_paths"}
        or not isinstance(values["package_paths"], list)
        or any(not isinstance(p, str) for p in values["package_paths"])
    ):
        raise StandaloneError("STANDALONE_WORKER_PROFILE_INVALID")
    runner = NativeRunner(
        Path(values["state_directory"]),
        package_paths=tuple(Path(p) for p in values["package_paths"]),
    )
    runner.ready()
    with NativeSandboxServer(Path(values["socket_path"]), runner) as server:
        control.ready()
        _serve(server, control)


_HANDLERS: dict[str, Callable[[WorkerProfile, WorkerControl], None]] = {
    "artifact": _artifact,
    "runtime": _runtime,
    "scheduler": _scheduler,
    "planning": _planning,
    "delivery": _delivery,
    "connections": _connections,
    "connectors": _connectors,
    "sandbox": _sandbox,
}


def run(
    profile: WorkerProfile, *, listen_fd: int | None = None, stopping: threading.Event | None = None
) -> None:
    if listen_fd is not None and (profile.role != "api" or not 3 <= listen_fd <= 1024):
        raise StandaloneError("STANDALONE_LISTENER_INVALID")
    control = WorkerControl(profile, stopping)
    with control.watch_parent():
        if profile.role == "api":
            _api(profile, control, listen_fd)
        else:
            _HANDLERS[profile.role](profile, control)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--listen-fd", type=int)
    args = parser.parse_args(argv)
    previous: dict[int, Any] = {}
    try:
        profile = WorkerProfile.load(args.profile)
        _environment()
        control = WorkerControl(profile)
        for number in (signal.SIGINT, signal.SIGTERM):
            previous[number] = signal.signal(number, lambda *_: control.request_stop())
        if args.listen_fd is not None and (
            profile.role != "api" or not 3 <= args.listen_fd <= 1024
        ):
            raise StandaloneError("STANDALONE_LISTENER_INVALID")
        with control.watch_parent():
            if profile.role == "api":
                _api(profile, control, args.listen_fd)
            else:
                _HANDLERS[profile.role](profile, control)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        # No settings, paths, SQL text, driver messages or credentials are logged.
        print("STANDALONE_WORKER_FAILED", file=sys.stderr, flush=True)
        return 1
    finally:
        for previous_number, handler in previous.items():
            signal.signal(previous_number, handler)


if __name__ == "__main__":
    raise SystemExit(main())
