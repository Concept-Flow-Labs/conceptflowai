"""Private native role profiles and bounded orchestration; no live services."""

import errno
import json
import os
import signal
import socket
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai.db import RuntimeRoleError
from conceptflowai.runtime.kernel import KernelError, NodeContext
from conceptflowai.standalone import workers
from conceptflowai.standalone.state import StandaloneError, write_private
from conceptflowai.standalone.storage import LocalStorage
from conceptflowai.standalone.workers import WorkerControl, WorkerProfile


@pytest.fixture
def home(tmp_path: Path) -> Path:
    result = tmp_path.resolve() / "installation"
    result.mkdir(mode=0o700)
    (result / "profiles").mkdir(mode=0o700)
    return result


def document(home: Path, role: str = "runtime") -> dict[str, Any]:
    result: dict[str, Any] = {
        "format": workers.PROFILE_FORMAT,
        "role": role,
        "installation_id": str(uuid4()),
        "parent_pid": os.getppid(),
        "home": str(home),
        "settings": {},
    }
    if role == "api":
        result["local_auth"] = {"password_hash": "1" * 64}
    return result


def profile(home: Path, role: str = "runtime", **changes: Any) -> WorkerProfile:
    data = document(home, role) | changes
    path = home / "profiles" / (role + ".json")
    write_private(path, data)
    return WorkerProfile.load(path)


@pytest.mark.parametrize("role", sorted(workers.ROLES))
def test_each_role_loads_only_its_owned_private_profile(home: Path, role: str) -> None:
    result = profile(home, role)
    assert result.role == role and result.parent_pid == os.getppid() and result.home == home
    assert result.local_auth == ({"password_hash": "1" * 64} if role == "api" else None)


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "wrong"},
        {"role": "owner"},
        {"installation_id": "bad"},
        {"parent_pid": 1},
        {"parent_pid": False},
        {"parent_pid": 999999999},
        {"settings": []},
        {"listen_port": 8765},
        {"local_auth": None},
        {"local_auth": {"password_hash": "x" * 64}},
        {"unknown": "private-secret"},
    ],
)
def test_invalid_profiles_fail_before_starting_a_worker(
    home: Path, changes: dict[str, Any]
) -> None:
    path = home / "profiles/runtime.json"
    write_private(path, document(home) | changes)
    with pytest.raises(StandaloneError) as error:
        WorkerProfile.load(path)
    assert "private-secret" not in str(error.value)


@pytest.mark.parametrize(
    "local",
    [
        None,
        {"password": "private-secret"},
        {"password_hash": "bad"},
        {"password_hash": "1" * 64, "password": "private-secret"},
    ],
)
def test_api_receives_only_a_hash_and_no_login_password(home: Path, local: Any) -> None:
    path = home / "profiles/api.json"
    write_private(path, document(home, "api") | {"local_auth": local})
    with pytest.raises(StandaloneError):
        WorkerProfile.load(path)


@pytest.mark.parametrize("port", [None, False, "8765", 1023, 65536])
def test_api_rejects_an_invalid_private_listen_port(home: Path, port: Any) -> None:
    with pytest.raises(StandaloneError, match="STANDALONE_WORKER_PROFILE_INVALID"):
        profile(home, "api", listen_port=port)


def test_profile_mode_symlink_parent_and_filename_are_checked(home: Path) -> None:
    result = profile(home)
    path = home / "profiles/runtime.json"
    path.chmod(0o644)
    with pytest.raises(StandaloneError):
        WorkerProfile.load(path)
    path.chmod(0o600)
    link = home / "profiles/alias.json"
    link.symlink_to(path)
    with pytest.raises(StandaloneError):
        WorkerProfile.load(link)
    other = home / "profiles/other.json"
    write_private(other, document(home))
    with pytest.raises(StandaloneError):
        WorkerProfile.load(other)
    assert result.home == home


def test_environment_has_no_dotenv_or_ambient_credential_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated = {
        "PATH": "/bin",
        "LANG": "C.UTF-8",
        "TMPDIR": "/private/tmp",
        "DATABASE_URL": "private-database",
        "OPENAI_API_KEY": "private-key",
        "PLANNING_ENABLED": "true",
        "HOME": "/private/home",
        "AWS_SECRET_ACCESS_KEY": "private-key",
    }
    monkeypatch.setattr(os, "environ", isolated)
    workers._environment()
    assert set(isolated) == {
        "PATH",
        "LANG",
        "TMPDIR",
        "PYTHONUNBUFFERED",
        "PYTHONDONTWRITEBYTECODE",
    }
    assert not any(
        "private-key" in value or "private-database" in value for value in isolated.values()
    )


def test_readiness_has_pid_birth_identity_but_no_settings_secrets(home: Path) -> None:
    instance = profile(home, settings={"secret": "private-marker"})
    control = WorkerControl(instance)
    with control.watch_parent():
        control.ready()
        record = json.loads((home / "run/runtime.json").read_text())
        assert record["ready"] is True and record["pid"] == os.getpid() and record["created"] > 0
        assert record["installation_id"] == str(instance.installation_id)
        assert "private-marker" not in json.dumps(record)
    stopped = json.loads((home / "run/runtime.json").read_text())
    assert stopped["ready"] is False and stopped["created"] == record["created"]
    assert (home / "run/runtime.json").stat().st_mode & 0o077 == 0


def test_parent_loss_requests_stop_without_signalling_an_unrelated_pid(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = WorkerControl(profile(home))
    callback = Mock()
    control._on_stop = callback
    kill = Mock(side_effect=AssertionError("never signal an arbitrary PID"))
    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(os, "getppid", lambda: 999999999)
    with control.watch_parent():
        assert control.stopping.wait(1)
    callback.assert_called()
    kill.assert_not_called()


def test_polling_loop_retries_safe_dependency_failures_and_stops_on_role_change(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    control = WorkerControl(profile(home))
    ticks = []

    def tick() -> bool:
        ticks.append(1)
        if len(ticks) == 1:
            raise SQLAlchemyError("private-database-secret")
        control.request_stop()
        return False

    workers._loop(control, tick, 0.001)
    assert len(ticks) == 2
    assert capsys.readouterr().err == "STANDALONE_WORKER_DEPENDENCY_UNAVAILABLE\n"
    control = WorkerControl(profile(home))
    with pytest.raises(RuntimeRoleError):
        workers._loop(control, Mock(side_effect=RuntimeRoleError("private")), 0.001)


def test_runtime_uses_sql_claims_and_bounded_outbox_ack_without_redis(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conceptflowai.runtime.configuration as runtime_configuration
    import conceptflowai.runtime.repository as repository
    import conceptflowai.runtime.transport as transport
    import conceptflowai.runtime.worker as implementation
    import conceptflowai.standalone.profiles as profiles

    cfg = SimpleNamespace(
        runtime_database_url=SecretStr("postgresql://fixture"),
        runtime_reconcile_interval_seconds=5,
        runtime_outbox_lease_seconds=30,
        runtime_poll_seconds=0.01,
    )
    constructor = Mock(return_value=cfg)
    monkeypatch.setattr(profiles, "NativeRuntimeSettings", constructor)
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", Mock(return_value=engine))
    verify = Mock()
    monkeypatch.setattr(repository, "verify_runtime_worker_role", verify)
    jobs = Mock()
    jobs.claim_outbox.return_value = SimpleNamespace(id=uuid4(), lease_token=uuid4())
    monkeypatch.setattr(repository, "RuntimeJobs", Mock(return_value=jobs))
    monkeypatch.setattr(runtime_configuration, "configured_kernel", Mock(return_value=Mock()))
    worker = Mock()
    worker.settings.runtime_worker_slots = 1
    worker.run_once.return_value = False
    monkeypatch.setattr(implementation, "RuntimeWorker", Mock(return_value=worker))
    redis = Mock(side_effect=AssertionError("Redis must not be created"))
    monkeypatch.setattr(transport, "RedisWakeups", redis)
    monkeypatch.setattr(workers, "_loop", lambda control, tick, interval: tick())
    instance = profile(home, settings={"marker": "role-private"})
    workers._runtime(instance, WorkerControl(instance))
    constructor.assert_called_once_with(_env_file=None, marker="role-private")
    verify.assert_called_once_with(engine)
    assert jobs.claim_outbox.call_count == 100 and jobs.complete_outbox.call_count == 100
    jobs.reconcile.assert_called_once()
    worker.run_once.assert_called_once()
    redis.assert_not_called()
    engine.dispose.assert_called_once()


def test_shutdown_propagates_to_context_and_executor_heartbeat() -> None:
    stopping = threading.Event()
    delegate = Mock(return_value={"answer": 42})
    executor = SimpleNamespace(run=delegate)
    context = NodeContext(uuid4(), uuid4(), uuid4(), uuid4())
    heartbeat = Mock(return_value=True)
    result = workers._StoppingExecutor(executor, stopping).run(
        Mock(), {}, "node", {}, context, heartbeat=heartbeat, timeout_seconds=10
    )
    assert result == {"answer": 42}
    passed_context = delegate.call_args.args[4]
    passed_heartbeat = delegate.call_args.kwargs["heartbeat"]
    assert not passed_context.cancelled() and passed_heartbeat()
    heartbeat.assert_called_once()
    stopping.set()
    assert passed_context.cancelled() and not passed_heartbeat()
    assert not context.cancelled()
    heartbeat.assert_called_once()


def test_shutdown_before_execution_preserves_unclaimed_side_effects() -> None:
    stopping = threading.Event()
    stopping.set()
    executor = Mock()
    with pytest.raises(KernelError) as error:
        workers._StoppingExecutor(executor, stopping).run(
            Mock(), {}, "node", {}, NodeContext(uuid4(), uuid4(), uuid4(), uuid4())
        )
    assert error.value.code == "EXECUTION_CANCELLED"
    executor.run.assert_not_called()


@pytest.mark.parametrize("initially_cancelled", [False, True])
def test_shutdown_wrapper_preserves_existing_cancellation(initially_cancelled: bool) -> None:
    executor = Mock()
    context = NodeContext(uuid4(), uuid4(), uuid4(), uuid4(), cancelled=lambda: initially_cancelled)
    workers._StoppingExecutor(executor, threading.Event()).run(
        Mock(), {}, "node", {}, context, heartbeat=lambda: True
    )
    assert executor.run.call_args.args[4].cancelled() is initially_cancelled


@pytest.mark.parametrize("role", ["artifact", "connections"])
def test_storage_worker_verifies_role_before_opening_files_and_disposes_on_error(
    home: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    import conceptflowai.artifacts.configuration as configuration

    settings_class = "ArtifactWorkerSettings" if role == "artifact" else "ConnectionWorkerSettings"
    database_key = "artifact_database_url" if role == "artifact" else "connection_database_url"
    cfg = SimpleNamespace(
        **{database_key: SecretStr("postgresql://fixture")}, connections_enabled=True
    )
    monkeypatch.setattr("conceptflowai.config." + settings_class, Mock(return_value=cfg))
    verifier = (
        "conceptflowai.artifacts.repository.verify_artifact_worker_role"
        if role == "artifact"
        else "conceptflowai.connections.repository._verify_connection_worker"
    )
    monkeypatch.setattr(verifier, Mock(side_effect=RuntimeRoleError("denied")))
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", Mock(return_value=engine))
    factory = Mock()
    monkeypatch.setattr(configuration, "storage_from_settings", factory)
    instance = profile(home, role)
    with pytest.raises(RuntimeRoleError):
        workers._HANDLERS[role](instance, WorkerControl(instance))
    factory.assert_not_called()
    engine.dispose.assert_called_once()


def test_artifact_worker_runs_validation_and_expired_pending_cleanup(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conceptflowai.artifacts.configuration as storage_config
    import conceptflowai.artifacts.repository as repository
    import conceptflowai.artifacts.worker as implementation
    import conceptflowai.config as config

    cfg = SimpleNamespace(
        artifact_database_url=SecretStr("postgresql://fixture"),
        artifact_cleanup_interval_seconds=60,
        artifact_poll_seconds=0.01,
    )
    monkeypatch.setattr(config, "ArtifactWorkerSettings", Mock(return_value=cfg))
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", Mock(return_value=engine))
    verify = Mock()
    monkeypatch.setattr(repository, "verify_artifact_worker_role", verify)
    monkeypatch.setattr(repository, "ArtifactJobs", Mock())
    storage = Mock(spec=LocalStorage)
    monkeypatch.setattr(storage_config, "storage_from_settings", Mock(return_value=storage))
    worker = Mock()
    worker.run_once.return_value = False
    worker.cleanup_once.return_value = SimpleNamespace(next_cursor=None)
    monkeypatch.setattr(implementation, "ArtifactWorker", Mock(return_value=worker))
    monkeypatch.setattr(workers, "_loop", lambda control, tick, interval: tick())
    instance = profile(home, "artifact")
    workers._artifact(instance, WorkerControl(instance))
    verify.assert_called_once_with(engine)
    storage.check_ready.assert_called_once()
    storage.cleanup_pending.assert_called_once()
    worker.run_once.assert_called_once()
    worker.cleanup_once.assert_called_once_with(None)
    storage.close.assert_called_once()
    engine.dispose.assert_called_once()


def test_scheduler_pins_the_native_python_policy_for_timer_admission(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import conceptflowai.config as config
    import conceptflowai.nodes.registry as registry
    import conceptflowai.scheduling.repository as repository
    import conceptflowai.triggers.worker as triggers

    cfg = SimpleNamespace(
        schedules_enabled=True,
        scheduler_database_url=SecretStr("postgresql://fixture"),
        python_nodes_enabled=True,
        sandbox_image_digest="sha256:" + "1" * 64,
        sandbox_policy_version="python-native-local-v1",
        ai_node_model="gpt-test-2026-01-15",
        ai_node_route=None,
        report_nodes_enabled=True,
        connectors_enabled=True,
        connector_broker_digest="sha256:" + "2" * 64,
        step_inline_json_max_bytes=262144,
        scheduler_poll_seconds=0.01,
    )
    monkeypatch.setattr(config, "SchedulerWorkerSettings", Mock(return_value=cfg))
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", Mock(return_value=engine))
    verify = Mock()
    monkeypatch.setattr(repository, "verify_scheduler_worker_role", verify)
    monkeypatch.setattr(repository, "SchedulerJobs", Mock())
    kernel = Mock()
    install = Mock(return_value=kernel)
    monkeypatch.setattr(registry, "installed_kernel", install)
    json_timers = Mock(return_value=1)
    monkeypatch.setattr(triggers, "process_due_json_triggers", json_timers)
    monkeypatch.setattr(workers, "_loop", lambda control, tick, interval: tick())
    instance = profile(home, "scheduler")
    workers._scheduler(instance, WorkerControl(instance))
    assert install.call_args.kwargs["python_policy_version"] == "python-native-local-v1"
    assert install.call_args.kwargs["python_image_digest"] == cfg.sandbox_image_digest
    assert install.call_args.kwargs["ai_node_model"] == cfg.ai_node_model
    json_timers.assert_called_once_with(cfg, engine, kernel)
    verify.assert_called_once_with(engine)
    engine.dispose.assert_called_once()


@pytest.mark.parametrize(
    "role,settings_class,flag",
    [
        ("planning", "PlanningWorkerSettings", "planning_enabled"),
        ("delivery", "DeliveryWorkerSettings", "delivery_enabled"),
        ("connections", "ConnectionWorkerSettings", "connections_enabled"),
        ("connectors", None, "connectors_enabled"),
    ],
)
def test_optional_worker_never_starts_a_disabled_service(
    home: Path, monkeypatch: pytest.MonkeyPatch, role: str, settings_class: str | None, flag: str
) -> None:
    cfg = SimpleNamespace(**{flag: False})
    if settings_class:
        monkeypatch.setattr("conceptflowai.config." + settings_class, Mock(return_value=cfg))
    else:
        monkeypatch.setattr(
            "conceptflowai.connectors.broker.BrokerSettings", Mock(return_value=cfg)
        )
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", engine)
    instance = profile(home, role)
    with pytest.raises(StandaloneError) as error:
        workers._HANDLERS[role](instance, WorkerControl(instance))
    assert error.value.code == "STANDALONE_WORKER_DISABLED"
    engine.assert_not_called()


@pytest.mark.parametrize("allowed", [False, None, 0, "true"])
def test_connector_role_verification_requires_exact_restricted_login(allowed: Any) -> None:
    queries = []

    class Connection:
        def scalar(self, query: Any) -> Any:
            queries.append(str(query))
            return allowed

    engine = Mock()

    @contextmanager
    def connect() -> Any:
        yield Connection()

    engine.connect = connect
    with pytest.raises(StandaloneError):
        workers._connector_role(engine)
    assert "conceptflowai_connector_worker" in queries[0] and "pg_auth_members" in queries[0]


def test_api_has_native_profile_identity_header_and_no_plaintext_password(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    import conceptflowai.api.app as implementation
    import conceptflowai.db as database
    import conceptflowai.standalone.profiles as profiles

    cfg = SimpleNamespace(
        database_url=SecretStr("postgresql://fixture"), app_public_origin="http://localhost:8000"
    )
    constructor = Mock(return_value=cfg)
    monkeypatch.setattr(profiles, "NativeAPISettings", constructor)
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", Mock(return_value=engine))
    verify = Mock()
    monkeypatch.setattr(database, "verify_runtime_role", verify)
    app = FastAPI()

    @app.get("/fixture")
    def fixture() -> dict[str, bool]:
        return {"ok": True}

    create = Mock(return_value=app)
    monkeypatch.setattr(implementation, "create_app", create)
    server = Mock()
    monkeypatch.setattr(uvicorn, "Server", Mock(return_value=server))
    instance = profile(home, "api")
    control = WorkerControl(instance)
    workers._api(instance, control, None)
    assert create.call_args.kwargs["deployment_profile"] == "native_standalone"
    assert create.call_args.kwargs["identity_provider"]._password_hash == bytes.fromhex("1" * 64)
    assert create.call_args.kwargs["login_limiter"] is not None
    server.run.assert_called_once_with(sockets=None)
    with TestClient(app) as client:
        response = client.get("/fixture")
        assert response.headers["x-conceptflowai-installation"] == str(instance.installation_id)
    verify.assert_called_once_with(engine)
    engine.dispose.assert_called_once()


@pytest.mark.parametrize("address", [("0.0.0.0", 8765), ("127.0.0.1", 8000), ("127.0.0.1", 8765)])
def test_api_checks_inherited_listener_against_its_private_listen_port(
    home: Path, monkeypatch: pytest.MonkeyPatch, address: tuple[str, int]
) -> None:
    import uvicorn

    import conceptflowai.api.app as implementation
    import conceptflowai.db as database
    import conceptflowai.standalone.profiles as profiles

    cfg = SimpleNamespace(
        database_url=SecretStr("postgresql://fixture"), app_public_origin="http://localhost:8000"
    )
    monkeypatch.setattr(profiles, "NativeAPISettings", Mock(return_value=cfg))
    engine = Mock()
    monkeypatch.setattr(workers, "_engine", Mock(return_value=engine))
    monkeypatch.setattr(database, "verify_runtime_role", Mock())
    monkeypatch.setattr(implementation, "create_app", Mock(return_value=FastAPI()))
    listener = Mock()
    listener.family = socket.AF_INET
    listener.getsockopt.return_value = socket.SOCK_STREAM
    listener.getsockname.return_value = address
    monkeypatch.setattr(socket, "socket", Mock(return_value=listener))
    monkeypatch.setattr(workers, "_listening_socket", Mock(return_value=True))
    server, server_config = Mock(), Mock()
    monkeypatch.setattr(uvicorn, "Server", Mock(return_value=server))
    monkeypatch.setattr(uvicorn, "Config", server_config)
    instance = profile(home, "api", listen_port=8765)
    control = WorkerControl(instance)
    if address == ("127.0.0.1", 8765):
        workers._api(instance, control, 99)
        assert server_config.call_args.kwargs["port"] == 8765
        server.run.assert_called_once_with(sockets=[listener])
    else:
        with pytest.raises(StandaloneError, match="STANDALONE_LISTENER_INVALID"):
            workers._api(instance, control, 99)
        server.run.assert_not_called()
    listener.close.assert_called_once()
    engine.dispose.assert_called_once()


def test_real_owned_loopback_socket_distinguishes_listening_from_only_bound() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        assert not workers._listening_socket(listener)
        listener.listen()
        assert workers._listening_socket(listener)
        assert listener.getblocking()


@pytest.mark.parametrize(
    "fd_matches, address_matches, status",
    [
        (True, True, psutil.CONN_LISTEN),
        (False, True, psutil.CONN_LISTEN),
        (True, False, psutil.CONN_LISTEN),
        (True, True, psutil.CONN_CLOSE),
    ],
)
def test_unsupported_socket_option_fallback_requires_exact_owned_listener(
    monkeypatch: pytest.MonkeyPatch, fd_matches: bool, address_matches: bool, status: str
) -> None:
    listener = Mock()
    listener.getsockopt.side_effect = OSError(errno.ENOPROTOOPT, "private-error")
    listener.fileno.return_value = 9
    listener.family = socket.AF_INET
    listener.getsockname.return_value = ("127.0.0.1", 8123)
    connection = SimpleNamespace(
        fd=9 if fd_matches else 10,
        family=socket.AF_INET,
        type=socket.SOCK_STREAM,
        laddr=("127.0.0.1", 8123 if address_matches else 8124),
        status=status,
    )
    process = Mock()
    process.net_connections.return_value = [connection]
    monkeypatch.setattr(psutil, "Process", Mock(return_value=process))
    assert workers._listening_socket(listener) is (
        fd_matches and address_matches and status == psutil.CONN_LISTEN
    )


def test_capability_server_thread_failure_reports_no_exception_details(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    instance = profile(home, "sandbox")
    server = Mock()
    server.serve_forever.side_effect = RuntimeError("private-provider-secret")
    with pytest.raises(StandaloneError) as error:
        workers._serve(server, WorkerControl(instance))
    assert error.value.code == "STANDALONE_CAPABILITY_SERVER_STOPPED"
    assert "private-provider-secret" not in capsys.readouterr().err
    server.closing.set.assert_called_once()
    server.shutdown.assert_called_once()


def test_main_routes_curated_profile_and_restores_signal_handlers(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance = profile(home)
    scrub = Mock()
    monkeypatch.setattr(workers, "_environment", scrub)
    previous = object()
    signals = Mock(return_value=previous)
    monkeypatch.setattr(signal, "signal", signals)
    seen = []

    def handler(value: WorkerProfile, control: WorkerControl) -> None:
        seen.append(value)
        control.ready()

    monkeypatch.setitem(workers._HANDLERS, "runtime", handler)
    assert workers.main(["--profile", str(home / "profiles/runtime.json")]) == 0
    assert seen == [instance] and scrub.call_count == 1
    assert signals.call_count == 4
    assert signals.call_args_list[-1].args == (signal.SIGTERM, previous)
    assert json.loads((home / "run/runtime.json").read_text())["ready"] is False


def test_main_never_logs_private_dependency_errors(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile(home)
    monkeypatch.setattr(workers, "_environment", Mock())
    monkeypatch.setattr(signal, "signal", Mock())
    monkeypatch.setitem(
        workers._HANDLERS,
        "runtime",
        Mock(side_effect=RuntimeError("private-password postgresql://owner:secret@host/db")),
    )
    assert workers.main(["--profile", str(home / "profiles/runtime.json")]) == 1
    assert capsys.readouterr().err == "STANDALONE_WORKER_FAILED\n"


@pytest.mark.parametrize(
    "role,descriptor", [("runtime", 99), ("api", 0), ("api", 2), ("api", 1025)]
)
def test_wrong_role_or_standard_stream_cannot_be_used_as_listener(
    home: Path, role: str, descriptor: int
) -> None:
    with pytest.raises(StandaloneError):
        workers.run(profile(home, role), listen_fd=descriptor)
