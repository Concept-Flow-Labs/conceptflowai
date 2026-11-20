"""Private local installation state, strict configuration and exclusive ownership."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

import pytest

from conceptflowai.standalone import state
from conceptflowai.standalone.postgres import LOGIN_ROLES
from conceptflowai.standalone.state import (
    Installation,
    StandaloneError,
    initialize,
    installation_lock,
    private_directory,
    read_json,
    read_private,
    user_configuration,
    write_private,
)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path.resolve() / "installation"


def test_new_installation_is_private_and_resume_preserves_all_credentials(home: Path) -> None:
    installation, created = initialize(home)
    assert created and installation.home == home
    assert set(installation.role_passwords) == LOGIN_ROLES
    assert len(set(installation.role_passwords.values())) == len(LOGIN_ROLES)
    assert read_json(home / "login.json") == {"username": "admin", "password": "admin"}
    assert read_json(home / "config.json") == {"format": "conceptflowai-native-config-v1"}
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", installation.owner_password)
    assert all(
        re.fullmatch(r"[A-Za-z0-9_-]{43}", password)
        for password in installation.role_passwords.values()
    )
    assert "admin" not in {installation.owner_password, *installation.role_passwords.values()}
    original = {path.name: path.read_bytes() for path in home.iterdir()}
    resumed, created = initialize(home)
    assert not created and resumed == installation
    assert {path.name: path.read_bytes() for path in home.iterdir()} == original
    assert stat.S_IMODE(home.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in home.iterdir())
    password = read_json(home / "login.json")["password"]
    assert hashlib.sha256(password.encode()).hexdigest() == installation.password_hash
    for secret in (
        installation.owner_password,
        installation.storage_key,
        installation.vault_key,
        *installation.role_passwords.values(),
    ):
        assert secret not in repr(installation)


def test_resume_preserves_existing_optional_service_settings(home: Path) -> None:
    initialize(home)
    path = home / "config.json"
    services = {
        "api": {},
        "planning": {"planning_enabled": False},
        "delivery": {},
        "connections": {},
        "connectors": {},
    }
    write_private(path, {"format": "conceptflowai-native-config-v1", **services})
    before = path.read_bytes()
    installation, created = initialize(home)
    assert not created
    assert user_configuration(installation) == services
    assert path.read_bytes() == before


def test_database_and_storage_credentials_remain_unique_between_default_logins(
    tmp_path: Path,
) -> None:
    first, _ = initialize(tmp_path.resolve() / "first")
    second, _ = initialize(tmp_path.resolve() / "second")
    assert (
        read_json(first.home / "login.json")
        == read_json(second.home / "login.json")
        == {
            "username": "admin",
            "password": "admin",
        }
    )
    assert first.owner_password != second.owner_password
    assert first.storage_key != second.storage_key
    assert first.vault_key != second.vault_key
    assert all(first.role_passwords[role] != second.role_passwords[role] for role in LOGIN_ROLES)


def test_legacy_generated_password_is_preserved_on_resume(home: Path) -> None:
    initialize(home)
    legacy_password = "legacy-owner-password-" + "a" * 21
    assert len(legacy_password) == 43
    write_private(home / "login.json", {"password": legacy_password})
    manifest = read_json(home / "installation.json")
    manifest["password_hash"] = hashlib.sha256(legacy_password.encode()).hexdigest()
    write_private(home / "installation.json", manifest)
    original = {path.name: path.read_bytes() for path in home.iterdir()}
    resumed, created = initialize(home)
    assert not created
    assert resumed.password_hash == manifest["password_hash"]
    assert {path.name: path.read_bytes() for path in home.iterdir()} == original


@pytest.mark.parametrize(
    "login",
    [
        {"username": "other", "password": "admin"},
        {"username": "Admin", "password": "admin"},
        {"username": None, "password": "admin"},
        {"username": "admin", "password": "short"},
        {"username": "admin", "password": 1},
        {"username": "admin", "password": "admin", "extra": True},
    ],
)
def test_invalid_local_login_configuration_is_rejected_without_reset(
    home: Path, login: dict[str, Any]
) -> None:
    initialize(home)
    write_private(home / "login.json", login)
    if isinstance(login["password"], str):
        manifest = read_json(home / "installation.json")
        manifest["password_hash"] = hashlib.sha256(login["password"].encode()).hexdigest()
        write_private(home / "installation.json", manifest)
    original = {path.name: path.read_bytes() for path in home.iterdir()}
    with pytest.raises(StandaloneError, match="INSTALLATION_INVALID"):
        initialize(home)
    assert {path.name: path.read_bytes() for path in home.iterdir()} == original


@pytest.mark.parametrize("name", ["unrelated", "login.json", "config.json"])
def test_nonempty_or_interrupted_home_is_preserved(home: Path, name: str) -> None:
    home.mkdir(mode=0o700)
    marker = home / name
    marker.write_text("existing private state")
    marker.chmod(0o600)
    with pytest.raises(StandaloneError, match="HOME_NOT_EMPTY"):
        initialize(home)
    assert marker.read_text() == "existing private state"
    assert not (home / "installation.json").exists()


def test_initialization_accepts_only_its_existing_private_launcher_lock(home: Path) -> None:
    with installation_lock(home):
        installation, created = initialize(home)
    assert created and installation.home == home


@pytest.mark.parametrize("mode", [0o755, 0o770, 0o777])
def test_shared_home_is_rejected_without_changing_permissions(home: Path, mode: int) -> None:
    home.mkdir(mode=mode)
    home.chmod(mode)
    with pytest.raises(StandaloneError, match="DIRECTORY_INVALID"):
        initialize(home)
    assert stat.S_IMODE(home.stat().st_mode) == mode and not list(home.iterdir())


def test_symlinked_home_and_ancestors_are_rejected_before_writing(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    target = root / "target"
    target.mkdir(mode=0o700)
    link = root / "link"
    link.symlink_to(target, target_is_directory=True)
    for home in (link, link / "new"):
        with pytest.raises(StandaloneError, match="DIRECTORY_INVALID"):
            initialize(home)
    assert not list(target.iterdir())


@pytest.mark.parametrize(
    "raw",
    [
        b"not JSON",
        b"[]",
        b'{"key":1,"key":2}',
        b'{"nested":{"key":1,"key":2}}',
        b'{"number":NaN}',
        b'{"number":Infinity}',
        b'{"number":-Infinity}',
        b'{"number":1e999}',
        b'{"number":-1e999}',
        b'"\xff"',
    ],
)
def test_json_parser_rejects_ambiguous_nonfinite_or_malformed_data(
    tmp_path: Path, raw: bytes
) -> None:
    path = tmp_path / "config.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    with pytest.raises(StandaloneError, match="CONFIGURATION_INVALID"):
        read_json(path)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "permissions", "oversize", "fifo"])
def test_private_reader_rejects_unsafe_files_without_modifying_them(
    tmp_path: Path, kind: str
) -> None:
    original = tmp_path / "original"
    original.write_text("private state")
    original.chmod(0o600)
    candidate = tmp_path / "candidate"
    if kind == "symlink":
        candidate.symlink_to(original)
    elif kind == "hardlink":
        candidate.hardlink_to(original)
    elif kind == "permissions":
        candidate = original
        candidate.chmod(0o644)
    elif kind == "oversize":
        candidate = original
    else:
        os.mkfifo(candidate, 0o600)
    with pytest.raises(StandaloneError, match="PRIVATE_FILE_INVALID"):
        read_private(candidate, limit=5 if kind == "oversize" else 100)
    assert original.read_text() == "private state"


@pytest.mark.parametrize("linked", ["symlink", "hardlink"])
def test_atomic_writes_never_replace_linked_private_files(tmp_path: Path, linked: str) -> None:
    home = tmp_path.resolve()
    original = home / "original.json"
    write_private(original, {"preserve": True})
    target = home / "target.json"
    if linked == "symlink":
        target.symlink_to(original)
    else:
        target.hardlink_to(original)
    with pytest.raises(StandaloneError):
        write_private(target, {"replace": True})
    assert json.loads(original.read_bytes()) == {"preserve": True}
    assert not list(home.glob(".*.tmp"))


def test_exclusive_write_preserves_existing_file_and_replacement_is_private(tmp_path: Path) -> None:
    path = tmp_path.resolve() / "config.json"
    write_private(path, {"version": 1}, replace=False)
    with pytest.raises(StandaloneError, match="WRITE_FAILED"):
        write_private(path, {"version": 2}, replace=False)
    assert read_json(path) == {"version": 1}
    write_private(path, {"version": 3})
    assert read_json(path) == {"version": 3}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob(".*.tmp"))


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "unrecognized"},
        {"id": "not-a-uuid"},
        {"owner_password": "invalid"},
        {"role_passwords": {}},
        {"storage_key": "invalid"},
        {"vault_key": "invalid"},
        {"password_hash": "invalid"},
        {"unknown": "secret-sentinel"},
    ],
)
def test_invalid_manifests_fail_closed_and_do_not_rotate_secrets(
    home: Path, changes: dict[str, Any]
) -> None:
    initialize(home)
    path = home / "installation.json"
    manifest = read_json(path) | changes
    write_private(path, manifest)
    before = path.read_bytes()
    with pytest.raises(StandaloneError, match="INSTALLATION_INVALID") as error:
        initialize(home)
    assert "secret-sentinel" not in str(error.value)
    assert path.read_bytes() == before


def test_login_password_and_manifest_hash_must_match_without_reset(home: Path) -> None:
    initialize(home)
    write_private(home / "login.json", {"password": "a" * 43})
    with pytest.raises(StandaloneError, match="INSTALLATION_INVALID"):
        Installation.load(home)
    assert read_json(home / "login.json") == {"password": "a" * 43}


@pytest.mark.parametrize("service", sorted(state.SERVICES))
@pytest.mark.parametrize(
    "key",
    [
        "database_url",
        "local_storage_signing_key",
        "object_store_bucket",
        "_env_file",
        "_secrets_dir",
    ],
)
def test_user_configuration_cannot_override_managed_settings(
    home: Path, service: str, key: str
) -> None:
    installation, _ = initialize(home)
    write_private(
        home / "config.json",
        {"format": "conceptflowai-native-config-v1", service: {key: "secret-sentinel"}},
    )
    with pytest.raises(StandaloneError, match="MANAGED_SETTING_OVERRIDE") as error:
        user_configuration(installation)
    assert "secret-sentinel" not in str(error.value)


@pytest.mark.parametrize(
    "key",
    [
        "planning_enabled",
        "openai_api_key",
        "anthropic_api_key",
        "gemini_api_key",
        "azure_openai_endpoint",
        "delivery_providers",
        "connection_providers",
    ],
)
def test_provider_settings_belong_to_their_worker_not_api(home: Path, key: str) -> None:
    installation, _ = initialize(home)
    write_private(
        home / "config.json", {"format": "conceptflowai-native-config-v1", "api": {key: True}}
    )
    with pytest.raises(StandaloneError, match="SERVICE_SETTING_MISPLACED"):
        user_configuration(installation)


def test_configuration_never_reads_a_dotenv_or_ambient_application_setting(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=dotenv-private-marker\n")
    monkeypatch.setenv("DATABASE_URL", "environment-private-marker")
    installation, _ = initialize(home)
    assert user_configuration(installation) == {service: {} for service in state.SERVICES}
    assert "private-marker" not in json.dumps(read_json(home / "installation.json"))


def test_lock_is_exclusive_and_released_after_exception(home: Path) -> None:
    with pytest.raises(RuntimeError, match="fixture"), installation_lock(home):
        with pytest.raises(StandaloneError, match="ALREADY_RUNNING"), installation_lock(home):
            pytest.fail("A second launcher acquired the installation")
        raise RuntimeError("fixture")
    with installation_lock(home):
        assert stat.S_IMODE((home / "launcher.lock").stat().st_mode) == 0o600


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "permissions"])
def test_lock_never_adopts_shared_or_linked_files(home: Path, kind: str) -> None:
    private_directory(home, create=True)
    source = home / "original"
    source.write_text("preserve")
    source.chmod(0o600)
    lock = home / "launcher.lock"
    if kind == "symlink":
        lock.symlink_to(source)
    elif kind == "hardlink":
        lock.hardlink_to(source)
    else:
        source.rename(lock)
        lock.chmod(0o644)
    with pytest.raises(StandaloneError, match="LOCK_INVALID"), installation_lock(home):
        pytest.fail("An unsafe launcher lock was accepted")
    assert (lock if kind == "permissions" else source).read_text() == "preserve"
