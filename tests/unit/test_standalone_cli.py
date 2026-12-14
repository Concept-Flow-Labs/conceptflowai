"""Native launcher lifecycle contracts using private fixtures, never live services."""

import errno
import hashlib
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import psutil
import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai import __version__
from conceptflowai.planning.configuration import PlanningConfiguration
from conceptflowai.sandbox import SandboxError
from conceptflowai.standalone import cli
from conceptflowai.standalone import sandbox as native_sandbox
from conceptflowai.standalone.postgres import DatabaseError, PostgresDatabase
from conceptflowai.standalone.state import (
    Installation,
    StandaloneError,
    initialize,
    installation_lock,
    read_json,
    write_private,
)

FIXTURE_DATABASE_URL = "postgresql://fixture-owner:fixture-secret@127.0.0.1/fixture"
DATABASE = PostgresDatabase(FIXTURE_DATABASE_URL)


@pytest.fixture
def installation(tmp_path: Path) -> Installation:
    result, _ = initialize(tmp_path.resolve() / "local-home")
    return result


def status_record(installation: Installation, **changes: Any) -> dict[str, Any]:
    return {
        "format": cli.STATUS_FORMAT,
        "installation_id": str(installation.id),
        "home": str(installation.home),
        "pid": 12345,
        "created": 1234.5,
        "command_hash": "a" * 64,
        "state": "ready",
        "url": "http://localhost:8765/app/",
        "version": __version__,
        "python": False,
        "children": [],
    } | changes


def process_fixture(monkeypatch: pytest.MonkeyPatch) -> Mock:
    process = Mock(spec=psutil.Process)
    process.uids.return_value = SimpleNamespace(real=os.getuid())
    process.create_time.return_value = 1234.5
    process.cmdline.return_value = ["/venv/bin/conceptflowai", "start", "--no-browser"]
    monkeypatch.setattr(psutil, "Process", Mock(return_value=process))
    return process


def test_upgrade_only_opens_the_owned_stopped_installation(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PostgresDatabase, "from_dotenv", Mock(return_value=DATABASE))
    upgrade = Mock()
    monkeypatch.setattr(cli, "upgrade_database", upgrade)

    args = ["upgrade", "--home", str(installation.home)]
    with installation_lock(installation.home):
        assert cli.main(args) == 2
    upgrade.assert_not_called()
    assert cli.main(args) == 0
    upgrade.assert_called_once_with(DATABASE, installation.role_passwords)


def test_start_parser_passes_explicit_profile_without_reading_dotenv(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Mock(return_value=0)
    monkeypatch.setattr(cli, "standalone", start)
    monkeypatch.setenv("DATABASE_URL", "synthetic-private-url")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-private-key")
    assert (
        cli.main(
            [
                "start",
                "--home",
                str(installation.home),
                "--port",
                "0",
                "--python",
                "required",
                "--no-browser",
                "--json",
            ]
        )
        == 0
    )
    start.assert_called_once_with(installation.home, 0, "required", False, True, web_port=None)


@pytest.mark.parametrize("arguments", [["unknown"], ["start", "--python", "unsafe"]])
def test_invalid_command_line_is_rejected_before_startup(arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(arguments)
    assert result.value.code == 2


def test_start_command_launches_the_complete_local_application(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = Mock(return_value=0)
    home = Mock(return_value=installation.home)
    monkeypatch.setattr(cli, "standalone", start)
    monkeypatch.setattr(cli, "_home", home)
    assert cli.main(["start"]) == 0
    home.assert_called_once_with(None)
    start.assert_called_once_with(installation.home, 8000, "auto", True, False, web_port=None)


def test_missing_azure_settings_name_required_fields_and_keep_key_private(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(os, "environ", {})
    with pytest.raises(ValidationError) as incomplete:
        PlanningConfiguration(_env_file=None, azure_openai_api_key=SecretStr("private-azure-key"))
    monkeypatch.setattr(cli, "standalone", Mock(side_effect=incomplete.value))
    assert cli.main(["start", "--home", str(installation.home)]) == 2
    output = capsys.readouterr()
    assert "AZURE_OPENAI_ENDPOINT" in output.err and "AZURE_OPENAI_DEPLOYMENT" in output.err
    assert "private-azure-key" not in output.out + output.err


def test_console_entrypoint_shows_help_without_touching_a_workspace_when_called_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home, start = Mock(), Mock()
    monkeypatch.setattr(cli, "standalone", start)
    monkeypatch.setattr(cli, "_home", home)
    monkeypatch.setattr(sys, "argv", ["/venv/bin/conceptflowai"])
    assert cli.main() == 0
    output = capsys.readouterr()
    assert "Run conceptflowai start" in output.out and output.err == ""
    home.assert_not_called()
    start.assert_not_called()


@pytest.mark.parametrize("prefix", [[], ["standalone"]])
def test_existing_scripted_start_commands_remain_compatible(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, prefix: list[str]
) -> None:
    start = Mock(return_value=0)
    monkeypatch.setattr(cli, "standalone", start)
    assert (
        cli.main(
            [
                *prefix,
                "--home",
                str(installation.home),
                "--port",
                "8080",
                "--python",
                "disabled",
                "--no-browser",
                "--json",
            ]
        )
        == 0
    )
    start.assert_called_once_with(installation.home, 8080, "disabled", False, True, web_port=None)


def test_help_starts_with_the_default_command_and_lists_everyday_actions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = Mock()
    monkeypatch.setattr(cli, "standalone", start)
    with pytest.raises(SystemExit) as result:
        cli.main(["--help"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "Run conceptflowai start to open your workflow editor" in output
    assert all(command in output for command in ("start", "login", "status", "stop", "workflow"))
    assert all(option not in output for option in ("standalone", "config", "--home", "--python"))
    start.assert_not_called()


def test_explicit_start_help_still_explains_custom_options(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(["start", "--help"])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert "usage: conceptflowai start" in output
    assert all(
        option in output for option in ("--home", "--port", "--python", "--no-browser", "--json")
    )


def test_version_needs_no_existing_installation(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(["--version"])
    assert result.value.code == 0 and capsys.readouterr().out.strip() == __version__


def test_config_prints_only_private_path_and_login_is_explicit(
    installation: Installation, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["config", "--home", str(installation.home)]) == 0
    output = capsys.readouterr()
    assert output.out.strip() == str(installation.home / "config.json") and not output.err
    assert cli.main(["login", "--home", str(installation.home)]) == 0
    output = capsys.readouterr()
    assert "username: admin" in output.out.lower()
    assert "password: admin" in output.out.lower()
    assert all(password not in output.out for password in installation.role_passwords.values())


def test_login_reports_legacy_password_without_rotating_it(
    installation: Installation, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy_password = "legacy-owner-password-" + "a" * 21
    assert len(legacy_password) == 43
    write_private(installation.home / "login.json", {"password": legacy_password})
    manifest = read_json(installation.home / "installation.json")
    manifest["password_hash"] = hashlib.sha256(legacy_password.encode()).hexdigest()
    write_private(installation.home / "installation.json", manifest)
    before = (installation.home / "login.json").read_bytes()
    assert cli.main(["login", "--home", str(installation.home)]) == 0
    output = capsys.readouterr()
    assert "username: admin" in output.out.lower() and legacy_password in output.out
    assert (installation.home / "login.json").read_bytes() == before


@pytest.mark.parametrize("command", ["status", "login"])
def test_missing_installation_offers_the_launch_command_without_creating_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    missing = tmp_path.resolve() / "new workspace"
    assert cli.main([command, "--home", str(missing)]) == 2
    assert not missing.exists()
    output = capsys.readouterr()
    assert output.out == "" and "STANDALONE_DIRECTORY_INVALID" in output.err
    assert "has not been started yet" in output.err
    assert shlex.split(output.err.splitlines()[-1].removeprefix("To prepare it, run ")) == [
        "conceptflowai",
        "init-db",
        "--home",
        str(missing),
    ]


def test_home_symlink_is_rejected(installation: Installation, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(installation.home, target_is_directory=True)
    with pytest.raises(StandaloneError, match="STANDALONE_DIRECTORY_INVALID"):
        cli._home(str(alias))


@pytest.mark.parametrize("available", [False, True])
def test_doctor_checks_resources_and_actual_confinement_without_initializing_a_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    available: bool,
) -> None:
    monkeypatch.setattr(PostgresDatabase, "from_dotenv", Mock(return_value=DATABASE))
    monkeypatch.setattr(cli, "web_directory", lambda: tmp_path)
    runner = Mock()
    if not available:
        runner.ready.side_effect = SandboxError("SANDBOX_NATIVE_UNAVAILABLE")
    factory = Mock(return_value=runner)
    monkeypatch.setattr(native_sandbox, "NativeRunner", factory)
    missing = tmp_path.resolve() / "new"
    assert cli.main(["doctor", "--home", str(missing)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["database_url"] == "configured" and output["frontend"]
    assert output["docker_required"] is False and output["redis_required"] is False
    assert output["native_python"] == (
        "available" if available else "unavailable; no unrestricted fallback"
    )
    runner.ready.assert_called_once()
    runner_directory = factory.call_args.args[0]
    assert runner_directory.name == "runner" and runner_directory != missing
    assert not runner_directory.parent.exists()
    assert not missing.exists()


def test_doctor_never_claims_availability_after_an_unexpected_probe_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(PostgresDatabase, "from_dotenv", Mock(return_value=DATABASE))
    monkeypatch.setattr(cli, "web_directory", lambda: tmp_path)
    runner = Mock()
    runner.ready.side_effect = OSError("synthetic-private-probe-detail")
    monkeypatch.setattr(native_sandbox, "NativeRunner", Mock(return_value=runner))
    assert cli.main(["doctor", "--home", str(tmp_path.resolve() / "new")]) == 2
    result = capsys.readouterr()
    assert "STANDALONE_CONFIGURATION_OR_STARTUP_INVALID" in result.err
    assert "synthetic-private-probe-detail" not in result.out + result.err


def test_status_reports_only_matching_live_owned_supervisor(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    process = process_fixture(monkeypatch)
    record = status_record(installation, command_hash=cli._command_hash(process))
    write_private(installation.home / "status.json", record)
    assert cli.main(["status", "--home", str(installation.home)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {
        "state": "ready",
        "url": record["url"],
        "home": str(installation.home),
        "version": __version__,
    }
    process.send_signal.assert_not_called()


@pytest.mark.parametrize("state", ["ready", "starting", "stopped"])
def test_status_is_readable_in_an_interactive_terminal(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    state: str,
) -> None:
    process = process_fixture(monkeypatch)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    record = status_record(installation, command_hash=cli._command_hash(process), state=state)
    write_private(installation.home / "status.json", record)
    assert cli.main(["status", "--home", str(installation.home)]) == 0
    assert capsys.readouterr().out.strip() == (
        f"Open ConceptFlowAI at {record['url']}"
        if state == "ready"
        else f"ConceptFlowAI is {state}."
    )
    process.send_signal.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["/venv/bin/conceptflowai", "start"],
        ["/venv/bin/python", "/venv/bin/conceptflowai", "start", "--port", "8080"],
        ["/venv/bin/python", "-m", "conceptflowai.standalone.cli", "start", "--no-browser"],
        ["/venv/bin/conceptflowai", "standalone", "--json"],
        ["/venv/bin/conceptflowai"],
        ["/venv/bin/conceptflowai", "--port", "8080", "--no-browser"],
        ["/venv/bin/conceptflowai", "--web-port", "8081", "--port", "8080"],
        ["/venv/bin/conceptflowai", "--web-port=8081", "--port=8080"],
        ["/venv/bin/python", "/venv/bin/conceptflowai"],
        ["/venv/bin/python", "-m", "conceptflowai.standalone.cli"],
        ["/venv/bin/python", "-I", "-m", "conceptflowai.standalone.cli", "--port", "8080"],
    ],
)
def test_status_and_stop_recognize_current_and_legacy_verified_launchers(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    process = process_fixture(monkeypatch)
    process.cmdline.return_value = command
    record = status_record(installation, command_hash=cli._command_hash(process))
    write_private(installation.home / "status.json", record)
    assert cli.main(["status", "--home", str(installation.home)]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "ready"
    assert cli.main(["stop", "--home", str(installation.home)]) == 0
    process.send_signal.assert_called_once_with(signal.SIGTERM)


@pytest.mark.parametrize("subcommand", ["status", "stop", "doctor", "login", "config"])
def test_management_commands_are_not_recognized_as_a_running_launcher(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, subcommand: str
) -> None:
    process = process_fixture(monkeypatch)
    process.cmdline.return_value = ["/venv/bin/conceptflowai", subcommand]
    record = status_record(installation, command_hash=cli._command_hash(process))
    assert cli._owned_supervisor(record) is None
    process.send_signal.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["/venv/bin/python", "-m", "conceptflowai.standalone.workers"],
        ["/venv/bin/python", "unrelated", "conceptflowai"],
        ["/venv/bin/myconceptflowai"],
    ],
)
def test_similarly_named_programs_are_not_recognized_as_the_default_launcher(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    process = process_fixture(monkeypatch)
    process.cmdline.return_value = command
    record = status_record(installation, command_hash=cli._command_hash(process))
    assert cli._owned_supervisor(record) is None


@pytest.mark.parametrize("mode", ["absent", "stopped", "stale"])
def test_status_and_stop_do_not_signal_stopped_or_reused_pids(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    process = process_fixture(monkeypatch)
    if mode != "absent":
        write_private(
            installation.home / "status.json",
            status_record(
                installation,
                state="stopped" if mode == "stopped" else "ready",
                created=1,
                command_hash=cli._command_hash(process),
            ),
        )
    assert cli.main(["status", "--home", str(installation.home)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "stopped" and result["url"] is None
    assert cli.main(["stop", "--home", str(installation.home)]) == 0
    assert "stopped" in capsys.readouterr().out
    process.send_signal.assert_not_called()
    process.wait.assert_not_called()


@pytest.mark.parametrize("mismatch", ["owner", "creation", "command", "argv", "pid"])
def test_supervisor_identity_fences_prevent_signalling_an_unrelated_process(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, mismatch: str
) -> None:
    process = process_fixture(monkeypatch)
    record = status_record(installation, command_hash=cli._command_hash(process))
    if mismatch == "owner":
        process.uids.return_value = SimpleNamespace(real=os.getuid() + 1)
    elif mismatch == "creation":
        process.create_time.return_value = 1234.6
    elif mismatch == "command":
        record["command_hash"] = "b" * 64
    elif mismatch == "argv":
        process.cmdline.return_value = ["/bin/python", "unrelated"]
        record["command_hash"] = cli._command_hash(process)
    else:
        record["pid"] = True
    assert cli._owned_supervisor(record) is None
    process.send_signal.assert_not_called()


@pytest.mark.parametrize("timeout", [False, True])
def test_stop_signals_only_verified_supervisor_and_never_escalates_to_arbitrary_pids(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    timeout: bool,
) -> None:
    process = process_fixture(monkeypatch)
    write_private(
        installation.home / "status.json",
        status_record(installation, command_hash=cli._command_hash(process)),
    )
    if timeout:
        process.wait.side_effect = psutil.TimeoutExpired(50)
    assert cli.main(["stop", "--home", str(installation.home)]) == (2 if timeout else 0)
    process.send_signal.assert_called_once_with(signal.SIGTERM)
    process.wait.assert_called_once_with(timeout=50)
    process.kill.assert_not_called()
    output = capsys.readouterr()
    assert ("STANDALONE_STOP_TIMEOUT" in output.err) is timeout


@pytest.mark.parametrize(
    "change",
    [{"format": "unknown"}, {"installation_id": str(uuid4())}, {"home": "/wrong"}],
)
def test_status_manifest_cannot_control_another_installation(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    process = process_fixture(monkeypatch)
    write_private(installation.home / "status.json", status_record(installation, **change))
    assert cli.main(["stop", "--home", str(installation.home)]) == 2
    process.send_signal.assert_not_called()


@pytest.mark.parametrize("change", [{"state": []}, {"url": None}])
def test_malformed_status_returns_safe_failure_instead_of_a_traceback(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    process = process_fixture(monkeypatch)
    write_private(
        installation.home / "status.json",
        status_record(installation, command_hash=cli._command_hash(process), **change),
    )
    assert cli.main(["status", "--home", str(installation.home)]) == 2
    process.send_signal.assert_not_called()


def test_spawn_passes_only_curated_environment_profile_and_inherited_listener(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = Mock(spec=subprocess.Popen)
    child.pid = 23456
    spawn = Mock(return_value=child)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    process_fixture(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-parent-secret")
    listener = Mock(spec=socket.socket)
    listener.fileno.return_value = 77
    profile = installation.home / "profiles/api.json"
    result = cli._spawn(installation, "api", profile, listener)
    args, kwargs = spawn.call_args
    assert args[0][1:] == [
        "-I",
        "-m",
        "conceptflowai.standalone.workers",
        "--profile",
        str(profile),
        "--listen-fd",
        "77",
    ]
    assert kwargs["env"] == {
        "PATH": os.defpath,
        "LANG": "C",
        "LC_ALL": "C",
        "PYTHONUNBUFFERED": "1",
    }
    assert kwargs["pass_fds"] == (77,) and kwargs["start_new_session"] is True
    assert kwargs["cwd"] == installation.home and kwargs["stdin"] == subprocess.DEVNULL
    assert result.process is child and result.created == 1234.5
    assert result.log_path.stat().st_mode & 0o077 == 0


def test_spawn_rejects_an_unsafe_log_before_starting_any_process(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = installation.home / "logs"
    logs.mkdir(mode=0o700)
    path = logs / "api.log"
    path.write_text("unrelated")
    path.chmod(0o644)
    spawn = Mock()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    with pytest.raises(StandaloneError, match="STANDALONE_LOG_INVALID"):
        cli._spawn(installation, "api", installation.home / "api.json")
    spawn.assert_not_called()
    assert path.read_text() == "unrelated"


def test_spawn_reaps_a_started_child_if_recording_its_identity_fails(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = Mock(spec=subprocess.Popen)
    child.pid = 23456
    child.poll.return_value = None
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=child))
    monkeypatch.setattr(psutil, "Process", Mock(side_effect=psutil.NoSuchProcess(child.pid)))
    with pytest.raises(StandaloneError, match="STANDALONE_WORKER_START_FAILED"):
        cli._spawn(installation, "runtime", installation.home / "runtime.json")
    child.terminate.assert_called_once()
    child.wait.assert_called_once()


@pytest.mark.parametrize("state", ["exited", "normal", "timeout"])
def test_child_shutdown_reaps_only_its_owned_popen(state: str, tmp_path: Path) -> None:
    process = Mock(spec=subprocess.Popen)
    process.poll.return_value = 0 if state == "exited" else None
    if state == "timeout":
        process.wait.side_effect = [subprocess.TimeoutExpired("fixture", 4), 0]
    cli.Child("runtime", process, 1234.5, tmp_path / "log").stop()
    if state == "exited":
        process.terminate.assert_not_called()
        process.wait.assert_not_called()
    else:
        process.terminate.assert_called_once()
        assert process.wait.call_count == (2 if state == "timeout" else 1)
        assert process.kill.call_count == (1 if state == "timeout" else 0)


def test_worker_ready_requires_matching_installation_role_and_birth_identity(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = Mock(spec=subprocess.Popen)
    process.pid = 23456
    process.poll.return_value = None
    child = cli.Child("runtime", process, 1234.5, installation.home / "log")
    run = installation.home / "run"
    run.mkdir(mode=0o700)
    path = run / "runtime.json"
    record = {
        "format": "conceptflowai-native-worker-v1",
        "installation_id": str(installation.id),
        "role": "runtime",
        "pid": process.pid,
        "created": child.created,
        "ready": True,
    }
    write_private(path, record)
    cli._wait_worker(installation, child, threading.Event())
    write_private(path, record | {"created": 1})
    monkeypatch.setattr(time, "monotonic", Mock(side_effect=[0, 0, 46]))
    stopping = Mock(spec=threading.Event)
    stopping.is_set.return_value = False
    with pytest.raises(StandaloneError, match="STANDALONE_WORKER_READY_TIMEOUT"):
        cli._wait_worker(installation, child, stopping)


@pytest.mark.parametrize("cancelled", [False, True])
def test_worker_startup_exits_safely_on_cancellation_or_early_exit(
    installation: Installation, cancelled: bool
) -> None:
    process = Mock(spec=subprocess.Popen)
    process.poll.return_value = 1
    child = cli.Child("runtime", process, 1234.5, installation.home / "log")
    stopping = threading.Event()
    if cancelled:
        stopping.set()
    with pytest.raises(
        StandaloneError,
        match="STANDALONE_STARTUP_CANCELLED" if cancelled else "STANDALONE_WORKER_EXITED_RUNTIME",
    ):
        cli._wait_worker(installation, child, stopping)


@pytest.mark.parametrize(
    ("body", "matching_header", "ready"),
    [
        (b'{"status":"ready"}', True, True),
        (b'{"status":"ready"}', False, False),
        (b'{"status":"starting"}', True, False),
        (b'"not-an-object"', True, False),
        (b"[]", True, False),
        (b"not-json", True, False),
        (b" " * 8193, True, False),
    ],
)
def test_http_readiness_requires_installation_header_and_bounded_object_json(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    matching_header: bool,
    ready: bool,
) -> None:
    process = Mock(spec=subprocess.Popen)
    process.poll.return_value = None
    child = cli.Child("api", process, 1234.5, installation.home / "log")
    response = Mock()
    response.headers = {
        "X-ConceptFlowAI-Installation": str(installation.id) if matching_header else str(uuid4())
    }
    response.read.return_value = body
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    opener = Mock()
    opener.open.return_value = response
    factory = Mock(return_value=opener)
    monkeypatch.setattr(urllib.request, "build_opener", factory)
    monkeypatch.setattr(time, "monotonic", Mock(side_effect=[0, 0, 31]))
    stopping = Mock(spec=threading.Event)
    stopping.is_set.return_value = False
    if ready:
        cli._wait_http("http://localhost:8765", installation, child, stopping)
    else:
        with pytest.raises(StandaloneError, match="STANDALONE_API_NOT_READY"):
            cli._wait_http("http://localhost:8765", installation, child, stopping)
    assert isinstance(factory.call_args.args[0], urllib.request.ProxyHandler)
    assert vars(factory.call_args.args[0])["proxies"] == {}


def launcher_fixture(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], Mock, list[Mock], Mock, Mock]:
    events: list[str] = []
    listener = Mock(spec=socket.socket)
    listener.getsockname.return_value = ("127.0.0.1", 8765)
    monkeypatch.setattr(socket, "socket", Mock(return_value=listener))
    monkeypatch.setattr(cli, "web_directory", lambda: installation.home)
    monkeypatch.setattr(PostgresDatabase, "from_dotenv", Mock(return_value=DATABASE))
    check = Mock()
    monkeypatch.setattr(cli, "check_database", check)
    monkeypatch.setattr(cli, "prepare_owner", Mock(return_value=uuid4()))
    monkeypatch.setattr(
        cli,
        "build_profiles",
        Mock(return_value={role: installation.home / role for role in ("runtime", "api")}),
    )
    signals = Mock(return_value=signal.SIG_DFL)
    monkeypatch.setattr(signal, "signal", signals)
    children: list[Mock] = []

    def spawn(*args: Any) -> Any:
        role = args[1]
        child = Mock()
        child.role = role
        child.created = 1234.5
        child.process.pid = 12345 + len(children)
        child.process.poll.return_value = None
        child.stop.side_effect = lambda: events.append(role)
        children.append(child)
        return child

    monkeypatch.setattr(cli, "_spawn", spawn)
    monkeypatch.setattr(cli, "_wait_worker", Mock())

    def ready(origin: str, instance: Installation, child: Any, stop: threading.Event) -> None:
        stop.set()

    monkeypatch.setattr(cli, "_wait_http", ready)
    return events, check, children, signals, listener


def test_supervisor_success_closes_listener_stops_children_in_reverse_and_retains_data(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events, check, children, signals, listener = launcher_fixture(installation, monkeypatch)
    original_login = read_json(installation.home / "login.json")
    assert cli.standalone(installation.home, 0, "disabled", False, True) == 0
    assert events == ["api", "runtime"]
    assert len(children) == 2
    check.assert_called_once_with(DATABASE, installation.role_passwords)
    assert signals.call_args_list[-2].args == (signal.SIGINT, signal.SIG_DFL)
    assert signals.call_args_list[-1].args == (signal.SIGTERM, signal.SIG_DFL)
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "ready" and result["python"] is False
    assert result["url"] == "http://localhost:8765/app/"
    assert original_login["password"] not in json.dumps(result)
    assert read_json(installation.home / "login.json") == original_login
    persisted = read_json(installation.home / "status.json")
    assert persisted["state"] == "stopped" and persisted["children"] == []
    listener.bind.assert_called_once_with(("127.0.0.1", 0))
    listener.close.assert_called()


def test_human_startup_reports_local_url_and_login_command_without_database_credentials(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launcher_fixture(installation, monkeypatch)
    assert cli.standalone(installation.home, 0, "disabled", False, False) == 0
    output = capsys.readouterr()
    assert output.out.startswith("Starting ConceptFlowAI")
    assert "Open ConceptFlowAI at http://localhost:8765/app/" in output.out
    assert "login --home" in output.out
    assert "Password:" not in output.out
    assert "Ctrl+C" in output.out and "doctor" not in output.out
    assert all(password not in output.out for password in installation.role_passwords.values())


def test_split_start_uses_backend_readiness_and_reports_the_web_url_without_built_assets(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, _, _, _, listener = launcher_fixture(installation, monkeypatch)
    monkeypatch.setattr(cli, "web_directory", Mock(side_effect=AssertionError))
    browser = Mock()
    monkeypatch.setattr("conceptflowai.standalone.cli.webbrowser.open", browser)
    wait_http = Mock(side_effect=cli._wait_http)
    monkeypatch.setattr(cli, "_wait_http", wait_http)

    assert (
        cli.main(
            [
                "start",
                "--home",
                str(installation.home),
                "--port",
                "8765",
                "--web-port",
                "8766",
                "--python",
                "disabled",
                "--json",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["url"] == "http://localhost:8766/app/"
    assert result["backend_url"] == "http://localhost:8765"
    assert wait_http.call_args.args[0] == result["backend_url"]
    listener.bind.assert_called_once_with(("127.0.0.1", 8765))
    browser.assert_not_called()


@pytest.mark.parametrize("web_port", [0, 1023, 65536, 8765])
def test_invalid_or_matching_web_port_never_starts_database(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, web_port: int
) -> None:
    _, check, _, _, listener = launcher_fixture(installation, monkeypatch)
    with pytest.raises(StandaloneError, match="STANDALONE_WEB_PORT_INVALID"):
        cli.standalone(installation.home, 8765, "disabled", False, False, web_port=web_port)
    listener.bind.assert_not_called()
    check.assert_not_called()


@pytest.mark.parametrize("custom_home", [False, True])
def test_resumed_startup_gives_copyable_login_command_without_reprinting_password(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    custom_home: bool,
) -> None:
    user_home = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(user_home))
    home = user_home / ("my workflows" if custom_home else ".conceptflowai")
    installation, _ = initialize(home)
    launcher_fixture(installation, monkeypatch)
    assert cli.standalone(home, 0, "disabled", False, False) == 0
    output = capsys.readouterr().out
    hint = next(
        line for line in output.splitlines() if line.startswith("For your sign-in details, run ")
    )
    expected = ["conceptflowai", "login"] + (["--home", str(home)] if custom_home else [])
    assert shlex.split(hint.removeprefix("For your sign-in details, run ")) == expected
    assert "Password:" not in output and "Ctrl+C" in output


def test_partial_worker_startup_failure_reaps_already_started_children(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, check, children, signals, _ = launcher_fixture(installation, monkeypatch)
    monkeypatch.setattr(
        cli,
        "_wait_worker",
        Mock(side_effect=[None, StandaloneError("STANDALONE_WORKER_EXITED_API")]),
    )
    with pytest.raises(StandaloneError, match="STANDALONE_WORKER_EXITED_API"):
        cli._run_locked(installation.home, 0, "disabled", False, True, database=DATABASE)
    assert events == ["api", "runtime"] and len(children) == 2
    assert read_json(installation.home / "status.json")["state"] == "stopped"
    check.assert_called_once_with(DATABASE, installation.role_passwords)
    assert signals.call_count == 4


def test_database_check_failure_restores_signal_handlers_and_never_spawns_workers(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, check, children, signals, listener = launcher_fixture(installation, monkeypatch)
    check.side_effect = DatabaseError("STANDALONE_DATABASE_UNAVAILABLE")
    with pytest.raises(DatabaseError, match="STANDALONE_DATABASE_UNAVAILABLE"):
        cli._run_locked(installation.home, 0, "disabled", False, True, database=DATABASE)
    assert signals.call_args_list[-2].args == (signal.SIGINT, signal.SIG_DFL)
    assert signals.call_args_list[-1].args == (signal.SIGTERM, signal.SIG_DFL)
    assert not children and not (installation.home / "status.json").exists()
    listener.close.assert_called_once()


@pytest.mark.parametrize("port", [-1, 80, 65536, True])
def test_invalid_port_never_starts_components(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, port: int
) -> None:
    listener = Mock()
    monkeypatch.setattr(socket, "socket", listener)
    with pytest.raises(StandaloneError, match="STANDALONE_PORT_INVALID"):
        cli._run_locked(installation.home, port, "disabled", False, True, database=DATABASE)
    listener.assert_not_called()


def test_safe_cli_failure_never_echoes_private_dependency_details(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "standalone", Mock(side_effect=OSError("synthetic-private-key")))
    assert cli.main(["start", "--home", str(installation.home)]) == 2
    output = capsys.readouterr()
    assert "STANDALONE_CONFIGURATION_OR_STARTUP_INVALID" in output.err
    assert "synthetic-private-key" not in output.err + output.out


@pytest.mark.parametrize("command", ["start", "init-db"])
def test_native_launch_requires_database_url_in_dotenv_before_creating_a_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATABASE_URL", FIXTURE_DATABASE_URL)
    home = tmp_path / "workspace"
    assert cli.main([command, "--home", str(home)]) == 2
    diagnostic = capsys.readouterr().err
    assert "STANDALONE_DATABASE_URL_REQUIRED" in diagnostic
    assert FIXTURE_DATABASE_URL not in diagnostic and not home.exists()


def test_init_db_initializes_local_state_once_and_uses_configured_postgresql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(f"DATABASE_URL={FIXTURE_DATABASE_URL}")
    setup = Mock()
    monkeypatch.setattr(cli, "initialize_database", setup)
    home = tmp_path / "workspace"
    args = ["init-db", "--home", str(home)]
    assert cli.main(args) == 0
    assert cli.main(args) == 0
    assert all(
        call.args[1] == Installation.load(home).role_passwords for call in setup.call_args_list
    )
    assert "fixture-secret" not in capsys.readouterr().out
    assert not (home / "postgres").exists()


def test_an_already_locked_installation_never_starts_a_second_supervisor(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(cli, "_run_locked", run)
    monkeypatch.setattr(cli, "web_directory", lambda: installation.home)
    monkeypatch.setattr(PostgresDatabase, "from_dotenv", Mock(return_value=DATABASE))
    with (
        installation_lock(installation.home),
        pytest.raises(StandaloneError, match="STANDALONE_ALREADY_RUNNING"),
    ):
        cli.standalone(installation.home, 8000, "disabled", False, False)
    run.assert_not_called()


def test_duplicate_launch_points_to_the_running_apps_address(
    installation: Installation, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "web_directory", lambda: installation.home)
    monkeypatch.setattr(PostgresDatabase, "from_dotenv", Mock(return_value=DATABASE))
    with installation_lock(installation.home):
        assert cli.main(["start", "--home", str(installation.home)]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert "already running" in output.err
    assert shlex.split(output.err.splitlines()[-1].removeprefix("To find its address, run ")) == [
        "conceptflowai",
        "status",
        "--home",
        str(installation.home),
    ]


@pytest.mark.parametrize("mode", ["auto", "required"])
def test_unavailable_python_is_never_advertised_or_replaced_with_unrestricted_execution(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    _, check, _, signals, _ = launcher_fixture(installation, monkeypatch)
    runner = Mock()
    runner.ready.side_effect = SandboxError("SANDBOX_NATIVE_UNAVAILABLE")
    monkeypatch.setattr(native_sandbox, "NativeRunner", Mock(return_value=runner))
    if mode == "required":
        with pytest.raises(StandaloneError, match="STANDALONE_NATIVE_PYTHON_UNAVAILABLE"):
            cli._run_locked(installation.home, 0, mode, False, True, database=DATABASE)
        check.assert_not_called()
    else:
        assert cli._run_locked(installation.home, 0, mode, False, True, database=DATABASE) == 0
        assert json.loads(capsys.readouterr().out)["python"] is False
    assert signals.call_count == 4
    runner.execute.assert_not_called()


def test_a_ready_native_probe_pins_the_profile_and_enables_capability(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    launcher_fixture(installation, monkeypatch)
    runner = Mock()
    runner.image = "sha256:" + "1" * 64
    factory = Mock(return_value=runner)
    monkeypatch.setattr(native_sandbox, "NativeRunner", factory)
    profiles = Mock(return_value={"api": installation.home / "api"})
    monkeypatch.setattr(cli, "build_profiles", profiles)
    assert cli._run_locked(installation.home, 0, "required", False, True, database=DATABASE) == 0
    factory.assert_called_once_with(installation.home / "native-runner")
    runner.ready.assert_called_once()
    assert profiles.call_args.kwargs["native_python"] is True
    assert profiles.call_args.kwargs["python_digest"] == runner.image
    assert json.loads(capsys.readouterr().out)["python"] is True


def test_listener_bind_failure_restores_handlers_and_does_not_initialize_a_database(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, check, _, signals, listener = launcher_fixture(installation, monkeypatch)
    listener.bind.side_effect = OSError("synthetic-occupied-port")
    with pytest.raises(OSError):
        cli._run_locked(installation.home, 8000, "disabled", False, True, database=DATABASE)
    listener.close.assert_called_once()
    check.assert_not_called()
    assert signals.call_count == 4


@pytest.mark.parametrize("custom_home", [False, True])
@pytest.mark.parametrize(
    ("flags", "python_mode", "open_browser", "json_output"),
    [
        ([], "auto", True, False),
        (["--python", "required", "--no-browser", "--json"], "required", False, True),
        (["--python", "disabled", "--json"], "disabled", True, True),
        (["--no-browser"], "auto", False, False),
    ],
)
def test_busy_port_recommends_an_available_port_for_the_same_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    custom_home: bool,
    flags: list[str],
    python_mode: str,
    open_browser: bool,
    json_output: bool,
) -> None:
    user_home = tmp_path.resolve()
    monkeypatch.setenv("HOME", str(user_home))
    home = user_home / ("workflows and files" if custom_home else ".conceptflowai")
    installation, _ = initialize(home)
    _, check, _, _, listener = launcher_fixture(installation, monkeypatch)
    listener.bind.side_effect = OSError(errno.EADDRINUSE, "private-error-detail")
    args = ["start", "--port", "9876", *flags] + (["--home", str(home)] if custom_home else [])
    assert cli.main(args) == 2
    output = capsys.readouterr()
    assert "Port 9876 is already in use" in output.err and "private-error-detail" not in output.err
    remedy = shlex.split(
        output.err.splitlines()[-1].removeprefix("To start on an available port, run ")
    )
    assert remedy == ["conceptflowai", "start", "--port", "0", *args[3:]]
    start = Mock(return_value=0)
    monkeypatch.setattr(cli, "standalone", start)
    assert cli.main(remedy[1:]) == 0
    start.assert_called_once_with(home, 0, python_mode, open_browser, json_output, web_port=None)
    listener.bind.assert_called_once_with(("127.0.0.1", 9876))
    check.assert_not_called()


@pytest.mark.parametrize("failure_point", ["bind", "listen"])
def test_non_conflicting_listener_errors_do_not_suggest_changing_ports(
    installation: Installation,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure_point: str,
) -> None:
    _, check, _, _, listener = launcher_fixture(installation, monkeypatch)
    failure = errno.EACCES if failure_point == "bind" else errno.EADDRINUSE
    getattr(listener, failure_point).side_effect = OSError(failure, "private-error-detail")
    assert cli.main(["start", "--port", "8765", "--home", str(installation.home)]) == 2
    output = capsys.readouterr()
    assert "already in use" not in output.err and "--port" not in output.err
    assert "private-error-detail" not in output.err
    check.assert_not_called()


def test_listener_constructor_failure_still_restores_signal_handlers(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, check, _, signals, listener = launcher_fixture(installation, monkeypatch)
    monkeypatch.setattr(socket, "socket", Mock(side_effect=OSError("synthetic-no-descriptors")))
    with pytest.raises(OSError):
        cli._run_locked(installation.home, 8000, "disabled", False, True, database=DATABASE)
    check.assert_not_called()
    listener.close.assert_not_called()
    assert signals.call_args_list[-2].args == (signal.SIGINT, signal.SIG_DFL)
    assert signals.call_args_list[-1].args == (signal.SIGTERM, signal.SIG_DFL)


def test_a_worker_crash_after_readiness_stops_all_remaining_components(
    installation: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, _, children, signals, _ = launcher_fixture(installation, monkeypatch)

    def crash(origin: str, instance: Installation, child: Any, stopping: threading.Event) -> None:
        child.process.poll.return_value = 1

    monkeypatch.setattr(cli, "_wait_http", crash)
    with pytest.raises(StandaloneError, match="STANDALONE_WORKER_EXITED"):
        cli._run_locked(installation.home, 0, "disabled", False, True, database=DATABASE)
    assert events == ["api", "runtime"] and len(children) == 2
    assert signals.call_count == 4
