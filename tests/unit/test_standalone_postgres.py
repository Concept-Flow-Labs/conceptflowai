"""Owned native PostgreSQL lifecycle and the existing migration/RLS boundary."""

from __future__ import annotations

import json
import os
import secrets
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil
import psycopg
import pytest
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from conceptflowai.auth.oidc import VerifiedIdentity
from conceptflowai.auth.store import AuthStore
from conceptflowai.db import create_database_engine, transaction, verify_runtime_role
from conceptflowai.standalone import postgres
from conceptflowai.standalone.migrations import schema_revision
from conceptflowai.standalone.postgres import LOGIN_ROLES, NativePostgres, NativePostgresError
from conceptflowai.tenancy.repository import TenancyRepository


def manager(home: Path, **extra: Any) -> NativePostgres:
    return NativePostgres(home.resolve(), secrets.token_urlsafe(32), uuid4().hex, **extra)


@pytest.mark.parametrize("identity", ["", "../outside", "a" * 31, "G" * 32, "a" * 33])
def test_installation_identity_is_bounded_and_cannot_escape_paths(
    tmp_path: Path, identity: str
) -> None:
    with pytest.raises(NativePostgresError, match="INSTALLATION_ID_INVALID"):
        NativePostgres(tmp_path, "a" * 32, identity)


@pytest.mark.parametrize("password", ["", "short", "a" * 24 + "\n", "a" * 24 + "\x00"])
def test_invalid_bootstrap_credentials_are_never_echoed(tmp_path: Path, password: str) -> None:
    with pytest.raises(NativePostgresError) as error:
        NativePostgres(tmp_path, password, uuid4().hex)
    assert str(error.value) == "STANDALONE_DATABASE_CREDENTIAL_INVALID"


def test_socket_url_scopes_role_and_database_without_exposing_password_in_repr(
    tmp_path: Path,
) -> None:
    server = manager(tmp_path)
    password = secrets.token_urlsafe(32)
    url = make_url(server.url("conceptflowai_app", SecretStr(password)))
    assert url.host == "localhost" and url.port == 5432 and url.username == "conceptflowai_app"
    assert url.password == password and url.query["host"] == str(server.socket_directory)
    assert len(os.fsencode(server.socket_directory / ".s.PGSQL.5432")) < 103
    assert password not in repr(server) and password not in repr(server.owner_password)
    with pytest.raises(NativePostgresError):
        server.url("postgres", password)
    with pytest.raises(NativePostgresError):
        server.url("conceptflowai_app", password, "foreign")


@pytest.mark.parametrize("mode", [0o755, 0o777])
def test_shared_home_permissions_are_rejected_before_database_creation(
    tmp_path: Path, mode: int
) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=mode)
    home.chmod(mode)
    server = manager(home)
    with pytest.raises(NativePostgresError, match="DIRECTORY_INVALID"):
        server.start()
    assert not (home / "postgres").exists()


def test_symlinked_home_is_rejected(tmp_path: Path) -> None:
    destination = tmp_path / "destination"
    destination.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(destination, target_is_directory=True)
    with pytest.raises(NativePostgresError, match="DIRECTORY_INVALID"):
        NativePostgres(link, "a" * 32, uuid4().hex)


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (
            b"FATAL: could not create shared memory segment: No space left on device\n"
            b"DETAIL: Failed system call was shmget(key=1, size=56, 03600).\n",
            "STANDALONE_DATABASE_SHARED_MEMORY_EXHAUSTED",
        ),
        (
            b'FATAL: could not write to file "pg_wal/fixture": No space left on device\n',
            "STANDALONE_DATABASE_INITIALIZATION_FAILED",
        ),
        (
            b"FATAL: could not create shared memory segment: Permission denied\n"
            b"DETAIL: Failed system call was shmget(key=1, size=56, 03600).\n",
            "STANDALONE_DATABASE_INITIALIZATION_FAILED",
        ),
    ],
)
def test_initdb_exposes_only_fixed_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: bytes, expected: str
) -> None:
    server = manager(tmp_path)
    server.state_directory.mkdir(mode=0o700)

    def failed_initdb(command: list[str], **kwargs: Any) -> None:
        assert kwargs["stderr"] == subprocess.PIPE
        password_file = next(
            arg.removeprefix("--pwfile=") for arg in command if arg.startswith("--pwfile=")
        )
        assert Path(password_file).is_file()
        raise subprocess.CalledProcessError(1, command, stderr=stderr + b"private fixture value")

    monkeypatch.setattr(subprocess, "run", failed_initdb)
    with pytest.raises(NativePostgresError) as error:
        server._initialize(tmp_path)
    assert str(error.value) == expected
    assert not server.initialized
    assert list(server.state_directory.iterdir()) == []


def test_unmarked_database_directory_is_never_adopted_or_reinitialized(tmp_path: Path) -> None:
    state = tmp_path / "postgres"
    state.mkdir(mode=0o700)
    foreign = state / "data"
    foreign.mkdir(mode=0o700)
    marker = foreign / "PG_VERSION"
    marker.write_text("18\n")
    marker.chmod(0o600)
    with pytest.raises(NativePostgresError, match="OWNERSHIP_INVALID"):
        manager(tmp_path).start()
    assert marker.read_text() == "18\n"
    assert not (state / "owner.json").exists()


def test_private_writer_never_truncates_or_follows_an_existing_file(tmp_path: Path) -> None:
    original = tmp_path / "private"
    original.write_text("preserved private data")
    original.chmod(0o600)
    for name in ("link", "hardlink"):
        path = tmp_path / name
        if name == "link":
            path.symlink_to(original)
        else:
            path.hardlink_to(original)
        with pytest.raises(NativePostgresError):
            postgres._private_file(path, b"replace")
        assert original.read_text() == "preserved private data"


def test_untrusted_socket_directory_is_preserved(tmp_path: Path) -> None:
    server = manager(tmp_path)
    server.socket_directory.mkdir(mode=0o700)
    foreign = server.socket_directory / "foreign"
    foreign.write_text("preserve")
    try:
        with pytest.raises(NativePostgresError, match="OWNERSHIP_INVALID"):
            server._claim(server.socket_directory / "owner.json")
        server.stop()
        assert foreign.read_text() == "preserve"
    finally:
        foreign.unlink()
        server.socket_directory.rmdir()


def test_owned_file_reader_rejects_symlink_hardlink_and_oversize(tmp_path: Path) -> None:
    original = tmp_path / "original"
    original.write_text("a" * 5000)
    original.chmod(0o600)
    symlink = tmp_path / "symlink"
    symlink.symlink_to(original)
    for path in (original, symlink):
        with pytest.raises(NativePostgresError, match="OWNERSHIP_INVALID"):
            postgres._read_private_json(path)
    original.write_text("{}")
    hardlink = tmp_path / "hardlink"
    hardlink.hardlink_to(original)
    with pytest.raises(NativePostgresError, match="OWNERSHIP_INVALID"):
        postgres._read_private_json(hardlink)


@dataclass
class NativeFixture:
    server: NativePostgres
    passwords: dict[str, str]


@pytest.fixture(scope="module")
def native(tmp_path_factory: pytest.TempPathFactory) -> Iterator[NativeFixture]:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("The native local profile requires a non-root Unix account")
    try:
        postgres.postgres_binaries()
    except NativePostgresError:
        pytest.skip("The standalone bundled database dependency is not installed")
    home = tmp_path_factory.mktemp("native-postgres")
    home.chmod(0o700)
    server = manager(home)
    passwords = {role: secrets.token_urlsafe(32) for role in LOGIN_ROLES}
    server.start()
    try:
        assert server.bootstrap(passwords)
        yield NativeFixture(server, passwords)
    finally:
        server.stop()
        assert not server.running and not server.socket_directory.exists()


def test_native_server_uses_only_private_scram_unix_sockets(native: NativeFixture) -> None:
    server = native.server
    with server.connect() as connection:
        assert connection.execute("SHOW listen_addresses").fetchone() == ("",)
        assert connection.execute("SHOW unix_socket_permissions").fetchone() == ("0700",)
        assert {
            row[0]
            for row in connection.execute(
                "SELECT auth_method FROM pg_hba_file_rules WHERE type='local'"
            )
        } == {"scram-sha-256"}
    assert stat.S_IMODE(server.socket_directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((server.state_directory / "postgres.log").stat().st_mode) == 0o600
    assert not list(server.state_directory.glob(".bootstrap-password-*"))
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(
            host=str(server.socket_directory),
            user="conceptflowai",
            dbname="postgres",
            password="wrong generated password",
            connect_timeout=1,
        )
    assert schema_revision(server) == "0024_dag_worker_gate"


def test_native_existing_tenancy_and_rls_work_without_relaxing_database_roles(
    native: NativeFixture,
) -> None:
    server = native.server
    engine = create_database_engine(
        server.url("conceptflowai_app", native.passwords["conceptflowai_app"])
    )
    try:
        verify_runtime_role(engine)
        auth, tenants = AuthStore(engine), TenancyRepository(engine)
        first = auth.sign_in(VerifiedIdentity("native-fixture", uuid4().hex, None, False), 600)[1]
        second = auth.sign_in(VerifiedIdentity("native-fixture", uuid4().hex, None, False), 600)[1]
        first_workspace = tenants.list_workspaces(first.user_id)[0]
        second_workspace = tenants.list_workspaces(second.user_id)[0]
        assert tenants.get_workspace(first.user_id, second_workspace.id) is None
        with transaction(
            engine, user_id=first.user_id, workspace_id=second_workspace.id
        ) as session:
            from sqlalchemy import text

            assert session.scalar(text("SELECT count(*) FROM workspaces")) == 0
        assert tenants.get_workspace(first.user_id, first_workspace.id) is not None
    finally:
        engine.dispose()


def test_second_manager_does_not_attach_or_remove_running_socket(native: NativeFixture) -> None:
    first = native.server
    second = NativePostgres(first.home, first.owner_password, first.install_id)
    with pytest.raises(NativePostgresError, match="ALREADY_RUNNING"):
        second.start()
    assert first.running
    assert (first.socket_directory / "owner.json").exists()
    with first.connect() as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)


def test_current_schema_resumes_without_reinitializing_or_rotating_passwords(
    native: NativeFixture,
) -> None:
    before = (native.server.state_directory / "owner.json").read_bytes()
    assert not native.server.bootstrap(native.passwords)
    assert (native.server.state_directory / "owner.json").read_bytes() == before
    changed = dict(native.passwords)
    changed["conceptflowai_app"] = secrets.token_urlsafe(32)
    with pytest.raises(NativePostgresError, match="CREDENTIAL_MISMATCH"):
        native.server.bootstrap(changed)
    assert not native.server.bootstrap(native.passwords)


def test_existing_schema_never_upgrades_implicitly(native: NativeFixture) -> None:
    with native.server.connect() as connection:
        connection.execute("UPDATE alembic_version SET version_num='0018_json_triggers'")
    try:
        with pytest.raises(NativePostgresError, match="MIGRATION_REVIEW_REQUIRED"):
            native.server.bootstrap(native.passwords)
        assert schema_revision(native.server) == "0018_json_triggers"
    finally:
        with native.server.connect() as connection:
            connection.execute("UPDATE alembic_version SET version_num='0024_dag_worker_gate'")


def test_existing_privileged_worker_is_rejected_and_not_silently_repaired(
    native: NativeFixture,
) -> None:
    with native.server.connect() as connection:
        connection.execute("ALTER ROLE conceptflowai_app SUPERUSER")
    try:
        with pytest.raises(NativePostgresError, match="ROLE_INVALID"):
            native.server.bootstrap(native.passwords)
        with native.server.connect() as connection:
            assert connection.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname='conceptflowai_app'"
            ).fetchone() == (True,)
    finally:
        with native.server.connect() as connection:
            connection.execute("ALTER ROLE conceptflowai_app NOSUPERUSER")


def test_native_restart_preserves_owned_data_and_retains_scope(tmp_path: Path) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("The native local profile requires a non-root Unix account")
    postgres.postgres_binaries()
    server = manager(tmp_path)
    passwords = {role: secrets.token_urlsafe(32) for role in LOGIN_ROLES}
    server.start()
    try:
        assert server.bootstrap(passwords)
        with server.connect() as connection:
            connection.execute("CREATE TABLE native_resume_test(value integer NOT NULL)")
            connection.execute("INSERT INTO native_resume_test VALUES(42)")
    finally:
        server.stop()
    second = NativePostgres(tmp_path, server.owner_password, server.install_id)
    second.start()
    try:
        assert not second.bootstrap(passwords)
        with second.connect() as connection:
            assert connection.execute("SELECT value FROM native_resume_test").fetchone() == (42,)
        ownership = json.loads((second.state_directory / "owner.json").read_text())
        assert ownership["installation_id"] == server.install_id
    finally:
        second.stop()


def test_database_guardian_cleans_its_child_after_launcher_sigkill(tmp_path: Path) -> None:
    if os.name != "posix" or os.geteuid() == 0:
        pytest.skip("The native local profile requires a non-root Unix account")
    code = """
import json, secrets, sys, time
from pathlib import Path
from uuid import uuid4
from conceptflowai.standalone.postgres import NativePostgres
server=NativePostgres(Path(sys.argv[1]), secrets.token_urlsafe(32), uuid4().hex)
server.start()
print(json.dumps({'pid':int((server.data_directory/'postmaster.pid').read_text().splitlines()[0]),'socket':str(server.socket_directory)}),flush=True)
time.sleep(60)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert process.stdout is not None
    record: dict[str, Any] = {}
    try:
        import select

        # A fresh cluster has separate bounded initialization and startup phases.
        ready, _, _ = select.select([process.stdout], [], [], 100)
        assert ready, "Owned native launcher did not become ready"
        line = process.stdout.readline()
        assert line, "Owned native launcher exited before becoming ready"
        record = json.loads(line)
        process.kill()
        process.wait(timeout=5)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and psutil.pid_exists(record["pid"]):
            time.sleep(0.05)
        assert not psutil.pid_exists(record["pid"])
        assert not (Path(record["socket"]) / ".s.PGSQL.5432").exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        if record and not psutil.pid_exists(record["pid"]):
            marker = Path(record["socket"]) / "owner.json"
            marker.unlink(missing_ok=True)
            Path(record["socket"]).rmdir()


def test_guardian_refuses_to_signal_a_different_executable(tmp_path: Path) -> None:
    from conceptflowai.standalone.postgres_guardian import stop_child

    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    try:
        created = psutil.Process(process.pid).create_time()
        assert not stop_child(process, created, "/not/postgres", str(tmp_path))
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=5)
