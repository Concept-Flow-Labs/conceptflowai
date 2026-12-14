"""An owned native PostgreSQL cluster; never discover or alter another installation."""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

import psutil
import psycopg
from pydantic import SecretStr
from sqlalchemy import URL

LOGIN_ROLES = frozenset(
    {
        "conceptflowai_app",
        "conceptflowai_artifact_worker",
        "conceptflowai_runtime_worker",
        "conceptflowai_planning_worker",
        "conceptflowai_delivery_worker",
        "conceptflowai_scheduler_worker",
        "conceptflowai_connection_worker",
        "conceptflowai_connector_worker",
        "conceptflowai_purge_operator",
    }
)
OWNER_ROLE = "conceptflowai"


class NativePostgresError(RuntimeError):
    """Fixed public diagnostics; native output and credentials never enter errors."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _secret(value: str | SecretStr) -> str:
    result = value.get_secret_value() if isinstance(value, SecretStr) else value
    if (
        not isinstance(result, str)
        or not 24 <= len(result) <= 1024
        or any(ord(char) < 33 or ord(char) > 126 for char in result)
    ):
        raise NativePostgresError("STANDALONE_DATABASE_CREDENTIAL_INVALID")
    return result


def _private_directory(path: Path, *, create: bool = False) -> None:
    if create:
        with contextlib.suppress(FileExistsError):
            path.mkdir(mode=0o700)
    try:
        info = path.lstat()
    except OSError:
        raise NativePostgresError("STANDALONE_DATABASE_DIRECTORY_INVALID") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
        or path != path.resolve()
    ):
        raise NativePostgresError("STANDALONE_DATABASE_DIRECTORY_INVALID")


def _private_file(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_EXCL
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise NativePostgresError("STANDALONE_DATABASE_FILE_INVALID")
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        raise NativePostgresError("STANDALONE_DATABASE_FILE_INVALID") from None


def _read_private_text(path: Path, *, max_bytes: int = 4096) -> str:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size > max_bytes
            ):
                raise ValueError
            return stream.read(max_bytes + 1).decode()
    except (OSError, ValueError, UnicodeError):
        raise NativePostgresError("STANDALONE_DATABASE_OWNERSHIP_INVALID") from None


def _read_private_json(path: Path) -> dict[str, Any]:
    try:
        result = json.loads(_read_private_text(path))
        if not isinstance(result, dict):
            raise ValueError
        return result
    except ValueError:
        raise NativePostgresError("STANDALONE_DATABASE_OWNERSHIP_INVALID") from None


def postgres_binaries() -> Path:
    """Locate wheel data without importing its optional process-management layer."""
    try:
        package = importlib.metadata.distribution("embedded-postgres")
        return Path(str(package.locate_file("embedded_postgres/pginstall/bin"))).resolve()
    except importlib.metadata.PackageNotFoundError:
        raise NativePostgresError("STANDALONE_DATABASE_BINARIES_MISSING") from None


class NativePostgres:
    """A single owned local cluster with SCRAM authentication and no TCP listener.

    The caller owns the installation lock and generates/persists its passwords.
    PostgreSQL files are retained on stop. Existing clusters are never reset,
    adopted, password-rotated, or upgraded implicitly.
    """

    def __init__(
        self,
        home: Path,
        owner_password: str | SecretStr,
        install_id: str,
        *,
        binaries: Path | None = None,
    ) -> None:
        if os.name != "posix":
            raise NativePostgresError("STANDALONE_DATABASE_PLATFORM_UNSUPPORTED")
        if re.fullmatch(r"[0-9a-f]{32}", install_id) is None:
            raise NativePostgresError("STANDALONE_INSTALLATION_ID_INVALID")
        if not home.is_absolute() or home != home.resolve():
            raise NativePostgresError("STANDALONE_DATABASE_DIRECTORY_INVALID")
        self.home = home
        self.install_id = install_id
        self.owner_password = SecretStr(_secret(owner_password))
        self.state_directory = home / "postgres"
        self.data_directory = self.state_directory / "data"
        self.socket_directory = (
            Path(tempfile.gettempdir()).resolve() / f"cfa-pg-{os.getuid()}-{install_id[:16]}"
        )
        self._binaries = binaries
        self._process: subprocess.Popen[bytes] | None = None
        self._log: IO[bytes] | None = None
        self._lock: int | None = None
        self._socket_claimed = False
        self._guardian_write: int | None = None
        self.version: str | None = None
        self.initialized = False

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def url(self, role: str, password: str | SecretStr, database: str = "conceptflowai") -> str:
        if role not in LOGIN_ROLES | {OWNER_ROLE} or database not in {"conceptflowai", "postgres"}:
            raise NativePostgresError("STANDALONE_DATABASE_ROLE_INVALID")
        return URL.create(
            "postgresql+psycopg",
            username=role,
            password=_secret(password),
            host="localhost",
            port=5432,
            database=database,
            query={
                "host": str(self.socket_directory),
                "hostaddr": "",
                "passfile": os.devnull,
                "options": "",
                "sslmode": "disable",
                "gssencmode": "disable",
            },
        ).render_as_string(hide_password=False)

    def admin_url(self, database: str = "conceptflowai") -> str:
        return self.url(OWNER_ROLE, self.owner_password, database)

    def connect_as(
        self, role: str, password: str | SecretStr, database: str = "conceptflowai"
    ) -> psycopg.Connection[Any]:
        if role not in LOGIN_ROLES | {OWNER_ROLE} or database not in {"conceptflowai", "postgres"}:
            raise NativePostgresError("STANDALONE_DATABASE_ROLE_INVALID")
        return psycopg.connect(
            host=str(self.socket_directory),
            hostaddr="",
            passfile=os.devnull,
            options="",
            sslmode="disable",
            gssencmode="disable",
            port=5432,
            dbname=database,
            user=role,
            password=_secret(password),
            connect_timeout=2,
        )

    def connect(self, database: str = "conceptflowai") -> psycopg.Connection[Any]:
        return self.connect_as(OWNER_ROLE, self.owner_password, database)

    def _ownership(self) -> dict[str, Any]:
        return {
            "format": "conceptflowai-native-postgres-v1",
            "installation_id": self.install_id,
            "data_directory": str(self.data_directory),
            "uid": os.getuid(),
        }

    def _claim(self, path: Path) -> None:
        expected = self._ownership()
        if path.exists() or path.is_symlink():
            if _read_private_json(path) != expected:
                raise NativePostgresError("STANDALONE_DATABASE_OWNERSHIP_INVALID")
        else:
            allowed = {"manager.lock"} if path.parent == self.state_directory else set()
            if any(child.name not in allowed for child in path.parent.iterdir()):
                raise NativePostgresError("STANDALONE_DATABASE_OWNERSHIP_INVALID")
            _private_file(path, json.dumps(expected, sort_keys=True).encode())

    def _acquire(self) -> None:
        import fcntl

        descriptor = os.open(
            self.state_directory / "manager.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            os.close(descriptor)
            raise NativePostgresError("STANDALONE_DATABASE_OWNERSHIP_INVALID")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(descriptor)
            raise NativePostgresError("STANDALONE_DATABASE_ALREADY_RUNNING") from None
        self._lock = descriptor

    @staticmethod
    def _environment() -> dict[str, str]:
        return {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"}

    def _binary_directory(self) -> Path:
        directory = self._binaries or postgres_binaries()
        try:
            for name in ("postgres", "initdb"):
                path = directory / name
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_mode & stat.S_IWOTH:
                    raise ValueError
                if not os.access(path, os.X_OK):
                    raise ValueError
            result = subprocess.run(
                [str(directory / "postgres"), "--version"],
                check=True,
                capture_output=True,
                timeout=10,
                env=self._environment(),
            )
            match = re.fullmatch(rb"postgres \(PostgreSQL\) (18\.\d+)\s*", result.stdout)
            if match is None:
                raise ValueError
            self.version = match[1].decode()
            return directory
        except (OSError, ValueError, subprocess.SubprocessError):
            raise NativePostgresError("STANDALONE_DATABASE_BINARY_INVALID") from None

    def _initialize(self, binaries: Path) -> None:
        if self.data_directory.exists() or self.data_directory.is_symlink():
            _private_directory(self.data_directory)
            try:
                if (
                    _read_private_text(self.data_directory / "PG_VERSION", max_bytes=16).strip()
                    != "18"
                ):
                    raise ValueError
            except (OSError, ValueError):
                raise NativePostgresError("STANDALONE_DATABASE_VERSION_REVIEW_REQUIRED") from None
            return
        descriptor, filename = tempfile.mkstemp(
            prefix=".bootstrap-password-", dir=self.state_directory
        )
        password_path = Path(filename)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(self.owner_password.get_secret_value().encode() + b"\n")
            subprocess.run(
                [
                    str(binaries / "initdb"),
                    "-D",
                    str(self.data_directory),
                    "--username=" + OWNER_ROLE,
                    "--pwfile=" + str(password_path),
                    "--auth-local=scram-sha-256",
                    "--auth-host=reject",
                    "--encoding=UTF8",
                    "--locale=C",
                    "--no-instructions",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=60,
                env=self._environment(),
            )
            self.initialized = True
        except (OSError, subprocess.SubprocessError) as error:
            if (
                isinstance(error, subprocess.CalledProcessError)
                and error.stderr
                and b"shared memory segment: No space left on device" in error.stderr
                and b"Failed system call was shmget(" in error.stderr
            ):
                raise NativePostgresError("STANDALONE_DATABASE_SHARED_MEMORY_EXHAUSTED") from None
            raise NativePostgresError("STANDALONE_DATABASE_INITIALIZATION_FAILED") from None
        finally:
            password_path.unlink(missing_ok=True)

    def _prepare(self) -> Path:
        if os.name != "posix" or os.geteuid() == 0:
            raise NativePostgresError("STANDALONE_DATABASE_PLATFORM_UNSUPPORTED")
        _private_directory(self.home)
        _private_directory(self.state_directory, create=True)
        self._acquire()
        self._claim(self.state_directory / "owner.json")
        binaries = self._binary_directory()
        self._initialize(binaries)
        pid_file = self.data_directory / "postmaster.pid"
        if pid_file.exists():
            try:
                pid = int(_read_private_text(pid_file).splitlines()[0])
                if psutil.pid_exists(pid):
                    raise NativePostgresError("STANDALONE_DATABASE_ALREADY_RUNNING")
            except (OSError, ValueError, IndexError):
                raise NativePostgresError("STANDALONE_DATABASE_OWNERSHIP_INVALID") from None
        _private_directory(self.socket_directory, create=True)
        if len(os.fsencode(self.socket_directory / ".s.PGSQL.5432")) >= 103:
            raise NativePostgresError("STANDALONE_DATABASE_SOCKET_PATH_INVALID")
        self._claim(self.socket_directory / "owner.json")
        self._socket_claimed = True
        return binaries

    def start(self) -> NativePostgres:
        if self.running:
            return self
        try:
            binaries = self._prepare()
            descriptor = os.open(
                self.state_directory / "postgres.log",
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
            )
            self._log = os.fdopen(descriptor, "ab")
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise NativePostgresError("STANDALONE_DATABASE_FILE_INVALID")
            command = [
                str(binaries / "postgres"),
                "-D",
                str(self.data_directory),
                "-c",
                "listen_addresses=",
                "-c",
                "port=5432",
                "-c",
                "unix_socket_directories=" + str(self.socket_directory),
                "-c",
                "unix_socket_permissions=0700",
                "-c",
                "password_encryption=scram-sha-256",
                "-c",
                "shared_buffers=32MB",
                "-c",
                "max_connections=60",
                "-c",
                "max_parallel_workers=0",
                "-c",
                "jit=off",
                "-c",
                "logging_collector=off",
                "-c",
                "log_statement=none",
                "-c",
                "log_min_error_statement=panic",
            ]
            read_descriptor, write_descriptor = os.pipe()
            self._guardian_write = write_descriptor
            try:
                self._process = subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        str(Path(__file__).with_name("postgres_guardian.py")),
                        str(os.getpid()),
                        str(read_descriptor),
                        str(self._log.fileno()),
                        *command,
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=self._log,
                    env=self._environment(),
                    pass_fds=(read_descriptor, self._log.fileno()),
                    start_new_session=True,
                )
            finally:
                os.close(read_descriptor)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and self.running:
                try:
                    with self.connect("postgres") as connection:
                        settings = connection.execute(
                            "SELECT current_setting('listen_addresses'), "
                            "current_setting('unix_socket_directories'), "
                            "current_setting('unix_socket_permissions')"
                        ).fetchone()
                        if settings != ("", str(self.socket_directory), "0700"):
                            raise NativePostgresError("STANDALONE_DATABASE_POLICY_INVALID")
                    return self
                except psycopg.OperationalError:
                    time.sleep(0.1)
            raise NativePostgresError("STANDALONE_DATABASE_START_FAILED")
        except NativePostgresError:
            self.stop()
            raise
        except (OSError, ValueError, psutil.Error):
            self.stop()
            raise NativePostgresError("STANDALONE_DATABASE_START_FAILED") from None

    def stop(self) -> None:
        process, self._process = self._process, None
        if self._guardian_write is not None:
            os.close(self._guardian_write)
            self._guardian_write = None
        if process is not None:
            try:
                if process.wait(timeout=22) == 71:
                    raise NativePostgresError("STANDALONE_DATABASE_STOP_INCOMPLETE")
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    process.send_signal(signal.SIGTERM)
                try:
                    process.wait(timeout=22)
                except subprocess.TimeoutExpired:
                    raise NativePostgresError("STANDALONE_DATABASE_STOP_INCOMPLETE") from None
        if self._log is not None:
            self._log.close()
            self._log = None
        marker = self.socket_directory / "owner.json"
        if self._socket_claimed:
            with contextlib.suppress(NativePostgresError, OSError):
                if _read_private_json(marker) == self._ownership() and {
                    p.name for p in self.socket_directory.iterdir()
                } == {"owner.json"}:
                    marker.unlink()
                    self.socket_directory.rmdir()
            self._socket_claimed = False
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    def bootstrap(self, role_passwords: Mapping[str, str | SecretStr]) -> bool:
        from conceptflowai.standalone.migrations import bootstrap_database

        if not self.running:
            raise NativePostgresError("STANDALONE_DATABASE_NOT_RUNNING")
        if set(role_passwords) != LOGIN_ROLES:
            raise NativePostgresError("STANDALONE_DATABASE_ROLE_INVALID")
        checked = {role: _secret(password) for role, password in role_passwords.items()}
        try:
            return bootstrap_database(self, checked)
        except NativePostgresError:
            raise
        except Exception:
            raise NativePostgresError("STANDALONE_DATABASE_BOOTSTRAP_FAILED") from None

    def __enter__(self) -> NativePostgres:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()
