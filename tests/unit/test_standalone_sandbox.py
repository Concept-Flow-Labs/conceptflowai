"""Native OS confinement and private broker protocol; no Docker or provider calls."""

import json
import platform
import socket
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import psutil
import pytest

from conceptflowai.sandbox.client import SandboxClient, capability_path
from conceptflowai.sandbox.errors import SandboxError
from conceptflowai.standalone import sandbox
from conceptflowai.standalone.sandbox import POLICY, NativeRunner, NativeSandboxServer

MAC = platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file()
NATIVE = pytest.mark.skipif(
    not MAC, reason="Actual macOS Seatbelt acceptance; Linux gates require bubblewrap"
)


@pytest.fixture
def runner(tmp_path: Path) -> NativeRunner:
    return NativeRunner(tmp_path.resolve() / "runner")


@pytest.mark.parametrize("path", [Path("relative"), Path("/private/tmp/../unreviewed")])
def test_state_paths_are_explicit(path: Path) -> None:
    with pytest.raises(SandboxError):
        NativeRunner(path)


def test_private_state_never_repairs_existing_permissions(tmp_path: Path) -> None:
    path = tmp_path / "state"
    path.mkdir(mode=0o755)
    with pytest.raises(SandboxError):
        NativeRunner(path.resolve())
    assert stat.S_IMODE(path.stat().st_mode) == 0o755


def test_symlink_state_directory_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(SandboxError):
        NativeRunner(link)
    assert link.is_symlink()


def test_unknown_host_is_not_an_unrestricted_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("conceptflowai.standalone.sandbox.platform.system", lambda: "unsupported")
    with pytest.raises(SandboxError) as error:
        NativeRunner(tmp_path.resolve() / "state")
    assert error.value.code == "SANDBOX_NATIVE_UNAVAILABLE"


def test_linux_without_bubblewrap_is_explicitly_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("conceptflowai.standalone.sandbox.platform.system", lambda: "Linux")
    monkeypatch.setattr("conceptflowai.standalone.sandbox.shutil.which", lambda _: None)
    with pytest.raises(SandboxError) as error:
        NativeRunner(tmp_path.resolve() / "state")
    assert error.value.code == "SANDBOX_NATIVE_UNAVAILABLE"


def test_policy_version_is_explicit_and_old_default_is_preserved(tmp_path: Path) -> None:
    assert SandboxClient(tmp_path / "broker.sock").expected_policy_version == "python-function-v1"
    assert (
        SandboxClient(
            tmp_path / "broker.sock", expected_policy_version=POLICY
        ).expected_policy_version
        == POLICY
    )
    with pytest.raises(SandboxError):
        SandboxClient(tmp_path / "broker.sock", expected_policy_version="unrestricted")


@NATIVE
def test_object_values_bind_to_keyword_parameters(runner: NativeRunner) -> None:
    assert runner.execute("def main(x, *, scale=2): return x * scale", {"x": 4}) == 8
    assert runner.execute("def main(**fields): return fields", {"space key": None}) == {
        "space key": None
    }
    assert runner.execute("def main(inputs): return inputs", [1, 2]) == [1, 2]


@NATIVE
def test_real_probe_and_general_stdlib_transformation(runner: NativeRunner) -> None:
    runner.ready()
    assert runner.ready_checked and runner.image.startswith("sha256:")
    result = runner.execute(
        """import decimal
from collections import Counter
def main(inputs):
    values = Counter(inputs["values"])
    return {"counts": dict(values), "decimal": str(decimal.Decimal("0.1") + decimal.Decimal("0.2"))}
""",
        {"values": ["x", "y", "x"]},
    )
    assert result == {"counts": {"x": 2, "y": 1}, "decimal": "0.3"}
    assert list(runner.state_directory.iterdir()) == []


@NATIVE
@pytest.mark.parametrize(
    "operation",
    [
        'open(inputs["marker"]).read()',
        'open(inputs["marker"], "w").write("changed")',
        'socket.create_connection(("127.0.0.1", inputs["port"]), timeout=1)',
        "os.fork()",
        'subprocess.run(["/usr/bin/true"], check=True)',
    ],
)
def test_host_files_network_and_process_creation_are_denied(
    runner: NativeRunner, tmp_path: Path, operation: str
) -> None:
    marker = tmp_path / "synthetic-private-data"
    marker.write_text("original")
    marker.chmod(0o600)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        code = f"""import os,socket,subprocess
def main(inputs):
    try:
        {operation}
        return {{"blocked": False}}
    except (OSError, PermissionError):
        return {{"blocked": True}}
"""
        assert runner.execute(code, {"marker": str(marker), "port": listener.getsockname()[1]}) == {
            "blocked": True
        }
    assert marker.read_text() == "original"
    assert list(runner.state_directory.iterdir()) == []


@NATIVE
def test_no_ambient_environment_or_source_prints_reach_outputs(
    runner: NativeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CFA_SYNTHETIC_SECRET", "synthetic-provider-value")
    result = runner.execute(
        """import os
def main(inputs):
    print("source-private-marker")
    return {"clean": "CFA_SYNTHETIC_SECRET" not in os.environ}
""",
        {},
    )
    assert result == {"clean": True}


@NATIVE
@pytest.mark.parametrize(
    "source",
    [
        'def main(inputs): raise RuntimeError("private-error-text")',
        'def main(inputs): return float("nan")',
        'def main(inputs): return {"bad": object()}',
    ],
)
def test_errors_never_expose_source_or_values(runner: NativeRunner, source: str) -> None:
    with pytest.raises(SandboxError) as error:
        runner.execute(source, {})
    assert "private" not in str(error.value)
    assert list(runner.state_directory.iterdir()) == []


@NATIVE
def test_result_byte_limit_is_enforced(runner: NativeRunner) -> None:
    with pytest.raises(SandboxError) as error:
        runner.execute('def main(inputs): return "x" * 270000', {})
    assert error.value.code == "SANDBOX_OUTPUT_LIMIT"


@NATIVE
@pytest.mark.parametrize("cancel", [False, True])
def test_timeout_and_cancellation_kill_reap_and_clean(runner: NativeRunner, cancel: bool) -> None:
    runner.ready()
    started = time.monotonic()
    with pytest.raises(SandboxError) as error:
        runner.execute(
            "import time\ndef main(inputs): time.sleep(5); return 1",
            {},
            timeout_seconds=0.2 if not cancel else 5,
            cancelled=(lambda: time.monotonic() - started >= 0.2) if cancel else None,
        )
    assert error.value.code == ("SANDBOX_CANCELLED" if cancel else "SANDBOX_TIMEOUT")
    assert time.monotonic() - started < 3
    assert list(runner.state_directory.iterdir()) == []


@NATIVE
def test_parent_monitors_resident_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "MEMORY_BYTES", 48 * 1024 * 1024)
    runner = NativeRunner(tmp_path.resolve() / "runner")
    with pytest.raises(SandboxError) as error:
        runner.execute(
            "import time\ndef main(inputs):\n"
            "    x = bytearray(96*1024*1024); time.sleep(5); return len(x)",
            {},
        )
    assert error.value.code == "SANDBOX_RESOURCE_LIMIT"
    assert list(runner.state_directory.iterdir()) == []


@NATIVE
def test_changed_runtime_fingerprint_fails_closed(
    runner: NativeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.ready()
    monkeypatch.setattr(runner, "_digest", lambda: "0" * 64)
    with pytest.raises(SandboxError) as error:
        runner.execute("def main(inputs): return inputs", {})
    assert error.value.code == "SANDBOX_POLICY_INVALID"


@NATIVE
def test_readiness_failure_does_not_delete_preexisting_marker(runner: NativeRunner) -> None:
    marker = runner.state_directory / "confinement-marker"
    marker.write_text("existing-owner-content")
    with pytest.raises(SandboxError):
        runner.ready()
    assert marker.read_text() == "existing-owner-content"


@NATIVE
def test_recovery_only_stops_exact_owned_process(runner: NativeRunner) -> None:
    process = subprocess.Popen(
        ["/bin/sleep", "10"], start_new_session=True, env={"PATH": "/usr/bin:/bin"}
    )
    try:
        created = psutil.Process(process.pid).create_time()
        path = runner.state_directory / f"job-{process.pid}.json"
        path.write_text(json.dumps({"pid": process.pid, "created": created, "image": runner.image}))
        path.chmod(0o600)
        runner.recover()
        process.wait(timeout=2)
        assert not psutil.pid_exists(process.pid) and not path.exists()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2)


@NATIVE
def test_recovery_refuses_mismatched_process_identity(runner: NativeRunner) -> None:
    process = subprocess.Popen(
        ["/bin/sleep", "10"], start_new_session=True, env={"PATH": "/usr/bin:/bin"}
    )
    try:
        path = runner.state_directory / f"job-{process.pid}.json"
        path.write_text(json.dumps({"pid": process.pid, "created": 0.0, "image": runner.image}))
        path.chmod(0o600)
        with pytest.raises(SandboxError) as error:
            runner.recover()
        assert error.value.code == "SANDBOX_CLEANUP_UNCERTAIN" and process.poll() is None
        with pytest.raises(SandboxError):
            runner.execute("def main(inputs): return inputs", {})
    finally:
        process.kill()
        process.wait(timeout=2)


@pytest.fixture
def server(runner: NativeRunner) -> Iterator[tuple[NativeSandboxServer, SandboxClient]]:
    runner.ready()
    # Darwin Unix sockets have a short address bound, independent of pytest's
    # potentially long test-specific temporary directory names.
    with tempfile.TemporaryDirectory(prefix="cfa-ns-", dir="/private/tmp") as directory:
        socket_path = Path(directory) / "native.sock"
        with NativeSandboxServer(socket_path, runner) as broker:
            thread = threading.Thread(
                target=broker.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
            )
            thread.start()
            try:
                yield (
                    broker,
                    SandboxClient(
                        socket_path,
                        expected_image_digest=runner.image,
                        expected_policy_version=POLICY,
                    ),
                )
            finally:
                broker.shutdown()
                thread.join(timeout=3)
        assert not socket_path.exists() and not capability_path(socket_path).exists()


@NATIVE
def test_actual_private_socket_protocol(server: tuple[NativeSandboxServer, SandboxClient]) -> None:
    broker, client = server
    assert client.readiness() == {
        "ready": True,
        "image_digest": broker.runner.image,
        "policy_version": POLICY,
    }
    assert client.execute('def main(inputs): return inputs["value"]*2', {"value": 21}) == 42
    with pytest.raises(SandboxError) as error:
        SandboxClient(broker.socket_path, expected_image_digest=broker.runner.image).readiness()
    assert error.value.code == "SANDBOX_POLICY_INVALID"


@NATIVE
def test_foreign_native_pin_cannot_dispatch(
    server: tuple[NativeSandboxServer, SandboxClient],
) -> None:
    broker, _ = server
    client = SandboxClient(
        broker.socket_path,
        expected_image_digest="sha256:" + "0" * 64,
        expected_policy_version=POLICY,
    )
    with pytest.raises(SandboxError) as error:
        client.execute("def main(inputs): return inputs", {})
    assert error.value.code == "SANDBOX_POLICY_INVALID"


@NATIVE
def test_failed_confinement_probe_never_advertises_ready(
    runner: NativeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "_run", lambda *a, **k: {"network_denied": False})
    with pytest.raises(SandboxError) as error:
        runner.ready()
    assert error.value.code == "SANDBOX_NATIVE_UNAVAILABLE" and not runner.ready_checked


@NATIVE
def test_approved_package_root_is_readonly_and_pinned(tmp_path: Path) -> None:
    packages = tmp_path / "site-packages"
    packages.mkdir()
    module = packages / "reviewed_local_math.py"
    module.write_text("def double(value): return value * 2\n")
    runner = NativeRunner(tmp_path.resolve() / "runner", package_paths=(packages,))
    assert (
        runner.execute(
            "import reviewed_local_math\n"
            "def main(inputs): return reviewed_local_math.double(inputs)",
            21,
        )
        == 42
    )
    assert (
        runner.execute(
            "def main(inputs):\n try:\n  open(inputs, 'w').write('changed')\n"
            "  return False\n except PermissionError: return True",
            str(module),
        )
        is True
    )
    module.write_text("def double(value): return 0\n")
    with pytest.raises(SandboxError) as error:
        runner.execute("def main(inputs): return inputs", {})
    assert error.value.code == "SANDBOX_POLICY_INVALID"


@NATIVE
def test_approved_package_symlinks_are_rejected(tmp_path: Path) -> None:
    packages = tmp_path / "site-packages"
    packages.mkdir()
    marker = tmp_path / "synthetic-private-marker"
    marker.write_text("synthetic")
    (packages / "escape.py").symlink_to(marker)
    with pytest.raises(SandboxError) as error:
        NativeRunner(tmp_path.resolve() / "runner", package_paths=(packages,))
    assert error.value.code == "SANDBOX_POLICY_INVALID"


@NATIVE
def test_host_unix_sockets_are_denied(runner: NativeRunner, tmp_path: Path) -> None:
    # A short owned address also proves that denied TCP is not the only gate.
    with tempfile.TemporaryDirectory(prefix="cfa-nu-", dir="/private/tmp") as directory:
        path = str(Path(directory) / "private.sock")
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(path)
            listener.listen()
            assert (
                runner.execute(
                    "import socket\ndef main(inputs):\n try:\n"
                    "  connection=socket.socket(socket.AF_UNIX); connection.connect(inputs)\n"
                    "  return False\n"
                    " except PermissionError: return True",
                    path,
                )
                is True
            )


@NATIVE
def test_legacy_policy_cannot_execute_against_native_server(
    server: tuple[NativeSandboxServer, SandboxClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    broker, _ = server

    def never_execute(*args: object, **kwargs: object) -> object:
        raise AssertionError("A mismatched policy must reject before user execution")

    monkeypatch.setattr(broker.runner, "execute", never_execute)
    legacy = SandboxClient(broker.socket_path, expected_image_digest=broker.runner.image)
    with pytest.raises(SandboxError) as error:
        legacy.execute("def main(inputs): return inputs", {})
    assert error.value.code == "SANDBOX_POLICY_INVALID"


@NATIVE
def test_kernel_sysctl_reads_are_denied(runner: NativeRunner) -> None:
    # Check a public OS key under the exact native policy. Using the trusted OS
    # utility avoids requiring an optional Homebrew libffi dependency and never
    # risks another process's environment, even if the denial regresses.
    command = runner._command()
    command = command[: command.index(str(runner.executable))]
    command = [
        "PYTHON=/usr/sbin/sysctl" if item.startswith("PYTHON=") else item for item in command
    ]
    result = subprocess.run(
        command + ["/usr/sbin/sysctl", "kern.ostype"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env={"PATH": "/usr/bin:/bin"},
        timeout=3,
    )
    assert result.returncode != 0
    assert b"Operation not permitted" in result.stderr or b"Permission denied" in result.stderr


@NATIVE
def test_linux_command_never_adds_host_home_or_network_authority(runner: NativeRunner) -> None:
    runner.system = "Linux"
    command = runner._command()
    assert all(
        flag in command
        for flag in (
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--cap-drop",
            "--remount-ro",
        )
    )
    assert command[command.index("--cap-drop") + 1] == "ALL"
    environments = [
        command[index + 1 : index + 3] for index, item in enumerate(command) if item == "--setenv"
    ]
    assert environments == [["PATH", "/usr/bin:/bin"], ["LANG", "C.UTF-8"]]
    roots = [command[index + 1] for index, item in enumerate(command) if item == "--ro-bind"]
    assert (
        "/" not in roots
        and str(Path.home()) not in roots
        and str(runner.state_directory) not in roots
    )


@NATIVE
def test_parent_monitors_thread_allowance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "MAX_NATIVE_THREADS", 5)
    runner = NativeRunner(tmp_path.resolve() / "runner")
    with pytest.raises(SandboxError) as error:
        runner.execute(
            "import threading,time\ndef main(inputs):\n for i in range(16):\n"
            "  threading.Thread(target=time.sleep,args=(5,),daemon=True).start()\n"
            " time.sleep(5); return True",
            {},
        )
    assert error.value.code == "SANDBOX_RESOURCE_LIMIT"
    assert list(runner.state_directory.iterdir()) == []


@NATIVE
def test_known_private_stale_probe_marker_is_recovered(runner: NativeRunner) -> None:
    marker = runner.state_directory / "confinement-marker"
    marker.write_text("synthetic-native-probe")
    marker.chmod(0o600)
    runner.ready()
    assert runner.ready_checked and not marker.exists()
