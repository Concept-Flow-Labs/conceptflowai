"""Install once, run one native local application, and retain its private data."""

from __future__ import annotations

import argparse
import contextlib
import errno
import hashlib
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from conceptflowai import __version__
from conceptflowai.standalone.defaults import DEFAULT_USERNAME
from conceptflowai.standalone.migrations import (
    check_database,
    initialize_database,
    upgrade_database,
)
from conceptflowai.standalone.postgres import DatabaseError, PostgresDatabase
from conceptflowai.standalone.profiles import (
    build_profiles,
    prepare_owner,
    web_directory,
)
from conceptflowai.standalone.state import (
    Installation,
    StandaloneError,
    initialize,
    installation_lock,
    private_directory,
    read_json,
    write_private,
)
from conceptflowai.standalone.workflow_cli import add_workflow_commands, workflow_command

STATUS_FORMAT = "conceptflowai-native-supervisor-v1"


def _command_hash(process: psutil.Process) -> str:
    return hashlib.sha256(json.dumps(process.cmdline(), separators=(",", ":")).encode()).hexdigest()


def _home(value: str | None) -> Path:
    path = Path(value).expanduser() if value else Path.home() / ".conceptflowai"
    if path.is_symlink():
        raise StandaloneError("STANDALONE_DIRECTORY_INVALID")
    return path.absolute().resolve()


def _local_command(home: Path, command: str, *options: str) -> str:
    arguments = ["conceptflowai", command, *options]
    if home != Path.home().resolve() / ".conceptflowai":
        arguments.extend(["--home", str(home)])
    return shlex.join(arguments)


def _status(installation: Installation, *, required: bool = False) -> dict[str, Any] | None:
    path = installation.home / "status.json"
    if not path.exists() and not path.is_symlink() and not required:
        return None
    value = read_json(path)
    if (
        value.get("format") != STATUS_FORMAT
        or value.get("installation_id") != str(installation.id)
        or value.get("home") != str(installation.home)
        or not isinstance(value.get("state"), str)
        or value["state"] not in {"starting", "ready", "stopped"}
        or not isinstance(value.get("url"), str)
    ):
        raise StandaloneError("STANDALONE_STATUS_INVALID")
    return value


def _owned_supervisor(value: dict[str, Any]) -> psutil.Process | None:
    try:
        pid, created = value["pid"], value["created"]
        if type(pid) is not int or pid <= 1 or not isinstance(created, (int, float)):
            return None
        process = psutil.Process(pid)
        if (
            process.uids().real != os.getuid()
            or abs(process.create_time() - created) > 0.001
            or _command_hash(process) != value["command_hash"]
        ):
            return None
        command = process.cmdline()
        if not _starts_application(command):
            return None
        return process
    except (KeyError, ValueError, TypeError, psutil.Error):
        return None


def _starts_application(command: list[str]) -> bool:
    arguments: list[str] | None = None
    for index in (0, 1):
        if len(command) > index and Path(command[index]).name == "conceptflowai":
            arguments = command[index + 1 :]
            break
    if arguments is None and "-m" in command:
        index = command.index("-m")
        if len(command) > index + 1 and command[index + 1] == "conceptflowai.standalone.cli":
            arguments = command[index + 2 :]
    if arguments is None:
        return False
    # Older supervisors used bare, flags-only, or standalone invocations.
    return (
        not arguments
        or arguments[0]
        in {
            "start",
            "standalone",
            "--home",
            "--port",
            "--web-port",
            "--python",
            "--no-browser",
            "--json",
        }
        or arguments[0].startswith(("--home=", "--port=", "--web-port=", "--python="))
    )


@dataclass
class Child:
    role: str
    process: subprocess.Popen[bytes]
    created: float
    log_path: Path

    def stop(self) -> None:
        if self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=3)


def _spawn(
    installation: Installation, role: str, profile: Path, listener: socket.socket | None = None
) -> Child:
    logs = private_directory(installation.home / "logs", create=True)
    path = logs / f"{role}.log"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    from stat import S_IMODE, S_ISREG

    info = os.fstat(descriptor)
    if (
        not S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or S_IMODE(info.st_mode) & 0o077
    ):
        os.close(descriptor)
        raise StandaloneError("STANDALONE_LOG_INVALID")
    args = [
        sys.executable,
        "-I",
        "-m",
        "conceptflowai.standalone.workers",
        "--profile",
        str(profile),
    ]
    if listener is not None:
        args.extend(["--listen-fd", str(listener.fileno())])
    process: subprocess.Popen[bytes] | None = None
    try:
        with os.fdopen(descriptor, "ab", buffering=0) as stream:
            process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=stream,
                env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C", "PYTHONUNBUFFERED": "1"},
                cwd=installation.home,
                start_new_session=True,
                pass_fds=() if listener is None else (listener.fileno(),),
            )
        return Child(role, process, psutil.Process(process.pid).create_time(), path)
    except (OSError, psutil.Error):
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        raise StandaloneError("STANDALONE_WORKER_START_FAILED") from None


def _wait_worker(installation: Installation, child: Child, stopping: threading.Event) -> None:
    deadline = time.monotonic() + 45
    while not stopping.is_set() and time.monotonic() < deadline:
        if child.process.poll() is not None:
            raise StandaloneError("STANDALONE_WORKER_EXITED_" + child.role.upper())
        path = installation.home / "run" / f"{child.role}.json"
        if path.exists():
            ready = read_json(path)
            if (
                ready.get("format") == "conceptflowai-native-worker-v1"
                and ready.get("installation_id") == str(installation.id)
                and ready.get("role") == child.role
                and ready.get("pid") == child.process.pid
                and ready.get("ready") is True
                and isinstance(ready.get("created"), (int, float))
                and abs(ready["created"] - child.created) < 0.001
            ):
                return
        stopping.wait(0.05)
    if stopping.is_set():
        raise StandaloneError("STANDALONE_STARTUP_CANCELLED")
    raise StandaloneError("STANDALONE_WORKER_READY_TIMEOUT")


def _wait_http(
    origin: str, installation: Installation, child: Child, stopping: threading.Event
) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 30
    while not stopping.is_set() and time.monotonic() < deadline:
        if child.process.poll() is not None:
            raise StandaloneError("STANDALONE_API_EXITED")
        try:
            with opener.open(origin + "/health/ready", timeout=1) as response:
                body = response.read(8193)
                document = json.loads(body) if len(body) <= 8192 else None
                if (
                    response.headers.get("X-ConceptFlowAI-Installation") == str(installation.id)
                    and isinstance(document, dict)
                    and document.get("status") == "ready"
                ):
                    return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        stopping.wait(0.1)
    raise StandaloneError("STANDALONE_API_NOT_READY")


def standalone(
    home: Path,
    port: int,
    python_mode: str,
    open_browser: bool,
    json_output: bool,
    *,
    web_port: int | None = None,
) -> int:
    if os.name != "posix":
        raise StandaloneError("STANDALONE_PLATFORM_UNSUPPORTED")
    database = PostgresDatabase.from_dotenv()
    if web_port is None:
        web_directory()
    with installation_lock(home):
        if not json_output:
            print("Starting ConceptFlowAI…", flush=True)
        return _run_locked(
            home, port, python_mode, open_browser, json_output, database=database, web_port=web_port
        )


def _run_locked(
    home: Path,
    port: int,
    python_mode: str,
    open_browser: bool,
    json_output: bool,
    *,
    database: PostgresDatabase,
    web_port: int | None = None,
) -> int:
    if os.name != "posix":
        raise StandaloneError("STANDALONE_PLATFORM_UNSUPPORTED")
    if type(port) is not int or port != 0 and not 1024 <= port <= 65535:
        raise StandaloneError("STANDALONE_PORT_INVALID")
    if web_port is not None and (
        type(web_port) is not int or not 1024 <= web_port <= 65535 or port == web_port
    ):
        raise StandaloneError("STANDALONE_WEB_PORT_INVALID")
    stopping = threading.Event()
    previous = {
        signum: signal.signal(signum, lambda *_: stopping.set())
        for signum in (signal.SIGINT, signal.SIGTERM)
    }
    children: list[Child] = []
    installation: Installation | None = None
    status: dict[str, Any] | None = None
    listener: socket.socket | None = None
    try:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as error:
            if port and error.errno == errno.EADDRINUSE:
                raise StandaloneError("STANDALONE_PORT_IN_USE") from None
            raise
        listener.listen(128)
        selected_port = listener.getsockname()[1]
        if selected_port == web_port:
            raise StandaloneError("STANDALONE_WEB_PORT_INVALID")
        manifest = home / "installation.json"
        if not manifest.exists() and not manifest.is_symlink():
            raise DatabaseError("STANDALONE_DATABASE_NOT_INITIALIZED")
        installation = Installation.load(home)
        from conceptflowai.sandbox import SandboxError
        from conceptflowai.standalone.sandbox import NativeRunner

        native_ready, native_digest = False, None
        if python_mode != "disabled":
            try:
                runner = NativeRunner(home / "native-runner")
                runner.ready()
                native_ready = True
                native_digest = runner.image if native_ready else None
            except SandboxError:
                native_ready = False
        if python_mode == "required" and not native_ready:
            raise StandaloneError("STANDALONE_NATIVE_PYTHON_UNAVAILABLE")
        check_database(database, installation.role_passwords)
        owner = prepare_owner(installation, database)
        profiles = build_profiles(
            installation,
            database,
            port=selected_port,
            parent_pid=os.getpid(),
            native_python=native_ready,
            python_digest=native_digest,
            owner=owner,
            web_port=web_port,
        )
        process = psutil.Process()
        origin = f"http://localhost:{selected_port}"
        web_origin = f"http://localhost:{web_port}" if web_port is not None else origin
        status = {
            "format": STATUS_FORMAT,
            "installation_id": str(installation.id),
            "home": str(home),
            "pid": os.getpid(),
            "created": process.create_time(),
            "command_hash": _command_hash(process),
            "state": "starting",
            "url": web_origin + "/app/",
            "version": __version__,
            "python": native_ready,
            "children": [],
        }
        write_private(home / "status.json", status)
        order = [
            role
            for role in (
                "connectors",
                "sandbox",
                "runtime",
                "artifact",
                "scheduler",
                "planning",
                "delivery",
                "connections",
                "api",
            )
            if role in profiles
        ]
        for role in order:
            child = _spawn(installation, role, profiles[role], listener if role == "api" else None)
            children.append(child)
            _wait_worker(installation, child, stopping)
            status["children"] = [
                {"role": item.role, "pid": item.process.pid, "created": item.created}
                for item in children
            ]
            write_private(home / "status.json", status)
        listener.close()
        _wait_http(origin, installation, children[-1], stopping)
        status["state"] = "ready"
        write_private(home / "status.json", status)
        if json_output:
            print(
                json.dumps(
                    {
                        "state": "ready",
                        "url": status["url"],
                        "home": str(home),
                        "pid": os.getpid(),
                        "python": native_ready,
                        "password_file": str(home / "login.json"),
                        **({"backend_url": origin} if web_port is not None else {}),
                    }
                ),
                flush=True,
            )
        else:
            if web_port is not None:
                print(f"Backend ready at {origin}. Start Vite in another terminal.", flush=True)
            print("Open ConceptFlowAI at " + status["url"], flush=True)
            print("For your sign-in details, run " + _local_command(home, "login"), flush=True)
            if python_mode == "auto" and not native_ready:
                print(
                    "Python function steps are unavailable on this computer. "
                    "Run conceptflowai doctor for details.",
                    flush=True,
                )
            print("Keep this terminal open while using the app. Press Ctrl+C to stop.", flush=True)
        if open_browser and web_port is None:
            with contextlib.suppress(Exception):
                webbrowser.open(status["url"])
        while not stopping.wait(0.2):
            if any(child.process.poll() is not None for child in children):
                raise StandaloneError("STANDALONE_WORKER_EXITED")
        return 0
    finally:
        if listener is not None:
            listener.close()
        for child in reversed(children):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                child.stop()
        try:
            if installation is not None and status is not None:
                status["state"], status["children"] = "stopped", []
                write_private(home / "status.json", status)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="conceptflowai",
        usage="conceptflowai <command>",
        description="Run conceptflowai start to open your workflow editor in a browser.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(
        dest="command",
        required=True,
        prog="conceptflowai",
        title="Commands",
        metavar="{init-db,start,login,status,stop,upgrade,workflow}",
    )
    start = commands.add_parser(
        "start", help="Start the local app", description="Start the local app."
    )
    start.add_argument("--home")
    start.add_argument(
        "--port", type=int, default=8000, help="localhost port; 0 selects an available port"
    )
    start.add_argument("--web-port", type=int, help="localhost port of a separate Vite dev server")
    start.add_argument("--python", choices=("auto", "required", "disabled"), default="auto")
    start.add_argument("--no-browser", action="store_true")
    start.add_argument(
        "--json", action="store_true", help="Print safe startup metadata without the password"
    )
    for command, description in (
        ("init-db", "Prepare an empty PostgreSQL database for this installation"),
        ("login", "Show your username and password"),
        ("status", "Show whether the app is running and where to open it"),
        ("stop", "Stop the app and keep your saved work"),
    ):
        selected = commands.add_parser(command, help=description, description=description)
        selected.add_argument("--home")
    for command, description in (
        ("doctor", "Check the installation and Python function support"),
        ("config", "Show the path to the configuration file"),
        ("upgrade", "Upgrade the database of a stopped local installation"),
    ):
        commands.add_parser(command, description=description).add_argument("--home")
    add_workflow_commands(commands.add_parser("workflow", help="Author and validate workflows"))
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        parser.print_help()
        return 0
    # Preserve the old explicit launcher and its flags-only form for existing scripts.
    if arguments[0] == "standalone":
        arguments[0] = "start"
    elif arguments[0].startswith("-") and arguments[0] not in {"-h", "--help", "--version"}:
        arguments.insert(0, "start")
    args = parser.parse_args(arguments)
    if args.command == "workflow":
        return workflow_command(args.workflow_command, args.path)
    try:
        home = _home(args.home)
        if args.command == "start":
            return standalone(
                home, args.port, args.python, not args.no_browser, args.json, web_port=args.web_port
            )
        if args.command == "doctor":
            result: dict[str, Any] = {
                "python": sys.version.split()[0],
                "platform_supported": os.name == "posix",
                "frontend": web_directory().is_dir(),
                "docker_required": False,
                "redis_required": False,
            }
            try:
                PostgresDatabase.from_dotenv()
                result["database_url"] = "configured"
            except DatabaseError as error:
                result["database_url"] = error.code
            from conceptflowai.sandbox import SandboxError
            from conceptflowai.standalone.sandbox import NativeRunner

            try:
                with tempfile.TemporaryDirectory(prefix="cfa-doctor-") as directory:
                    NativeRunner(Path(directory).resolve() / "runner").ready()
                result["native_python"] = "available"
            except SandboxError:
                result["native_python"] = "unavailable; no unrestricted fallback"
            if home.exists():
                installation = Installation.load(home)
                result["installation"] = str(installation.id)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command in {"status", "login"}:
            try:
                home.lstat()
            except FileNotFoundError:
                print(
                    "This workspace has not been started yet (STANDALONE_DIRECTORY_INVALID).\n"
                    "To prepare it, run " + _local_command(home, "init-db"),
                    file=sys.stderr,
                )
                return 2
        if args.command == "init-db":
            database = PostgresDatabase.from_dotenv()
            with installation_lock(home):
                installation, _ = initialize(home)
                initialize_database(database, installation.role_passwords)
            print("PostgreSQL database is ready.")
            return 0
        installation = Installation.load(home)
        if args.command == "config":
            print(home / "config.json")
            return 0
        if args.command == "upgrade":
            database = PostgresDatabase.from_dotenv()
            with installation_lock(home):
                upgrade_database(database, installation.role_passwords)
            print("Local database is up to date.")
            return 0
        if args.command == "login":
            print("Username: " + DEFAULT_USERNAME)
            print("Password: " + read_json(home / "login.json")["password"])
            return 0
        value = _status(installation)
        running = (
            _owned_supervisor(value)
            if value is not None and value.get("state") in {"starting", "ready"}
            else None
        )
        if args.command == "status":
            live = value if running is not None else None
            state = live["state"] if live else "stopped"
            url = live["url"] if live else None
            if sys.stdout.isatty():
                print(
                    f"Open ConceptFlowAI at {url}"
                    if state == "ready"
                    else f"ConceptFlowAI is {state}."
                )
            else:
                print(
                    json.dumps(
                        {"state": state, "url": url, "home": str(home), "version": __version__},
                        sort_keys=True,
                    )
                )
            return 0
        if running is None:
            print("This local installation is stopped.")
            return 0
        running.send_signal(signal.SIGTERM)
        try:
            running.wait(timeout=50)
        except psutil.TimeoutExpired:
            raise StandaloneError("STANDALONE_STOP_TIMEOUT") from None
        print("Stopped the owned local installation; data is retained.")
        return 0
    except (StandaloneError, DatabaseError) as error:
        if error.code == "STANDALONE_ALREADY_RUNNING":
            print(
                f"ConceptFlowAI is already running ({error.code}).\n"
                "To find its address, run " + _local_command(home, "status"),
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_PORT_IN_USE":
            retry_options = ["--port", "0"]
            if args.web_port is not None:
                retry_options.extend(["--web-port", str(args.web_port)])
            if args.python != "auto":
                retry_options.extend(["--python", args.python])
            if args.no_browser:
                retry_options.append("--no-browser")
            if args.json:
                retry_options.append("--json")
            print(
                f"Port {args.port} is already in use ({error.code}).\n"
                "To start on an available port, run "
                + _local_command(home, "start", *retry_options),
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_WEB_PORT_INVALID":
            print(
                "Choose distinct API and web ports. The web port must be 1024–65535 "
                f"({error.code}).",
                file=sys.stderr,
            )
        elif error.code in {"STANDALONE_DATABASE_URL_REQUIRED", "STANDALONE_DATABASE_URL_INVALID"}:
            print(
                "Set DATABASE_URL to your PostgreSQL administrator URL in the launch "
                f"directory's .env ({error.code}).",
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_DATABASE_NOT_INITIALIZED":
            print(
                f"Prepare a PostgreSQL database for this workspace ({error.code}). Run "
                + _local_command(home, "init-db"),
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_DATABASE_ADMIN_REQUIRED":
            print(
                f"Database setup and upgrades require a PostgreSQL superuser ({error.code}).",
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_DATABASE_ROLE_EXISTS":
            print(
                "This PostgreSQL server already has ConceptFlowAI roles. Use a server "
                f"with the role names available ({error.code}).",
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_AI_NODE_PROVIDER_NOT_CONFIGURED":
            print(
                "Set api.ai_node_provider to a provider ID configured in this installation.",
                file=sys.stderr,
            )
        elif error.code == "STANDALONE_MIGRATION_REVIEW_REQUIRED":
            print(
                error.code
                + ". Back up the stopped installation, then run "
                + _local_command(home, "upgrade"),
                file=sys.stderr,
            )
        else:
            print(error.code + ". Review the local profile and its private logs.", file=sys.stderr)
        return 2
    except SQLAlchemyError:
        print("Could not connect to the configured PostgreSQL database.", file=sys.stderr)
        return 2
    except (ValueError, OSError, psutil.Error) as error:
        message = "STANDALONE_CONFIGURATION_OR_STARTUP_INVALID. Review the private logs."
        if isinstance(error, ValidationError) and any(
            detail["type"] == "azure_openai_settings_incomplete"
            for detail in error.errors(
                include_url=False, include_context=False, include_input=False
            )
        ):
            message = (
                "For Azure OpenAI, set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_DEPLOYMENT "
                "alongside AZURE_OPENAI_API_KEY, then restart."
            )
        print(message, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
