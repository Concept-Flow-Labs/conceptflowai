"""Owner-only, explicitly owned local installation and process configuration."""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from conceptflowai.planning.provider_presets import AZURE_CONFIG_FIELDS, PRESET_KEY_FIELDS
from conceptflowai.standalone.defaults import DEFAULT_PASSWORD, DEFAULT_USERNAME
from conceptflowai.standalone.postgres import LOGIN_ROLES

FORMAT = "conceptflowai-native-installation-v1"
CONFIG_FORMAT = "conceptflowai-native-config-v1"
MAX_CONFIG_BYTES = 1_048_576
SERVICES = frozenset({"api", "planning", "delivery", "connections", "connectors"})
MANAGED_SETTINGS = frozenset(
    {
        "database_url",
        "artifact_database_url",
        "runtime_database_url",
        "scheduler_database_url",
        "planning_database_url",
        "ai_node_route",
        "delivery_database_url",
        "connection_database_url",
        "connector_database_url",
        "operations_database_url",
        "redis_url",
        "app_public_origin",
        "api_public_origin",
        "web_assets_directory",
        "sandbox_socket_path",
        "sandbox_image_digest",
        "sandbox_policy_version",
        "connector_socket_path",
        "connector_broker_digest",
        "local_storage_directory",
        "local_storage_signing_key",
        "local_storage_public_origin",
        "connector_vault_keys",
        "connector_vault_active_key",
        "python_nodes_enabled",
        "connectors_enabled",
        "report_nodes_enabled",
        "artifacts_enabled",
        "schedules_enabled",
        "json_triggers_enabled",
        "oidc_issuer_url",
        "oidc_client_id",
        "oidc_client_secret",
    }
)


class StandaloneError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def private_directory(path: Path, *, create: bool = False) -> Path:
    try:
        # Check existing ancestors before mkdir can follow one into another home.
        if not path.is_absolute() or path != path.resolve():
            raise ValueError
        if create:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
            or path != path.resolve()
        ):
            raise ValueError
    except (OSError, ValueError):
        raise StandaloneError("STANDALONE_DIRECTORY_INVALID") from None
    return path


def read_private(path: Path, *, limit: int = MAX_CONFIG_BYTES) -> bytes:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size > limit
            ):
                raise ValueError
            result = stream.read(limit + 1)
        if len(result) > limit:
            raise ValueError
        return result
    except (OSError, ValueError):
        raise StandaloneError("STANDALONE_PRIVATE_FILE_INVALID") from None


def write_private(path: Path, value: Any, *, replace: bool = True) -> None:
    private_directory(path.parent)
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode() + b"\n"
    if len(data) > MAX_CONFIG_BYTES:
        raise StandaloneError("STANDALONE_CONFIGURATION_TOO_LARGE")
    temporary = path.with_name("." + path.name + "." + uuid4().hex + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            if path.exists() or path.is_symlink():
                read_private(path)
            os.replace(temporary, path)
        else:
            os.link(temporary, path, follow_symlinks=False)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError:
        raise StandaloneError("STANDALONE_CONFIGURATION_WRITE_FAILED") from None
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path: Path) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError("Use finite JSON numbers")

    def finite_float(value: str) -> float:
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("Use finite JSON numbers")
        return result

    try:
        result = json.loads(
            read_private(path),
            object_pairs_hook=unique,
            parse_constant=invalid_constant,
            parse_float=finite_float,
        )
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, UnicodeError, RecursionError):
        raise StandaloneError("STANDALONE_CONFIGURATION_INVALID") from None


@dataclass(frozen=True)
class Installation:
    home: Path
    id: UUID
    role_passwords: dict[str, str] = field(repr=False)
    storage_key: str = field(repr=False)
    vault_key: str = field(repr=False)
    password_hash: str = field(repr=False)

    @classmethod
    def load(cls, home: Path) -> Installation:
        private_directory(home)
        value = read_json(home / "installation.json")
        try:
            if (
                set(value) - {"owner_password"}
                != {
                    "format",
                    "id",
                    "role_passwords",
                    "storage_key",
                    "vault_key",
                    "password_hash",
                }
                or value["format"] != FORMAT
            ):
                raise ValueError
            identity = UUID(value["id"])
            if str(identity) != value["id"] or set(value["role_passwords"]) != LOGIN_ROLES:
                raise ValueError
            passwords = list(value["role_passwords"].values())
            if "owner_password" in value:  # Existing installations may retain the legacy field.
                passwords.append(value["owner_password"])
            for token in passwords:
                if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None:
                    raise ValueError
            for key in (value["storage_key"], value["vault_key"]):
                if len(base64.b64decode(key, validate=True)) != 32:
                    raise ValueError
            if (
                not isinstance(value["password_hash"], str)
                or re.fullmatch(r"[0-9a-f]{64}", value["password_hash"]) is None
            ):
                raise ValueError
            password = read_json(home / "login.json")
            if (
                set(password) not in ({"password"}, {"username", "password"})
                or password.get("username", DEFAULT_USERNAME) != DEFAULT_USERNAME
                or not isinstance(password["password"], str)
                or not (
                    password["password"] == DEFAULT_PASSWORD
                    or re.fullmatch(r"[A-Za-z0-9_-]{43}", password["password"]) is not None
                )
                or not secrets.compare_digest(
                    hashlib.sha256(password["password"].encode()).hexdigest(),
                    value["password_hash"],
                )
            ):
                raise ValueError
            return cls(
                home,
                identity,
                value["role_passwords"],
                value["storage_key"],
                value["vault_key"],
                value["password_hash"],
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            raise StandaloneError("STANDALONE_INSTALLATION_INVALID") from None


def initialize(home: Path) -> tuple[Installation, bool]:
    if home.is_symlink():
        raise StandaloneError("STANDALONE_DIRECTORY_INVALID")
    private_directory(home, create=True)
    if (home / "installation.json").exists():
        return Installation.load(home), False
    if any(path.name != "launcher.lock" for path in home.iterdir()):
        raise StandaloneError("STANDALONE_HOME_NOT_EMPTY")
    password = DEFAULT_PASSWORD
    value = {
        "format": FORMAT,
        "id": str(uuid4()),
        "role_passwords": {role: secrets.token_urlsafe(32) for role in sorted(LOGIN_ROLES)},
        "storage_key": base64.b64encode(secrets.token_bytes(32)).decode(),
        "vault_key": base64.b64encode(secrets.token_bytes(32)).decode(),
        "password_hash": hashlib.sha256(password.encode()).hexdigest(),
    }
    # The installation manifest is committed last. Interrupted initialization is
    # refused rather than replacing or guessing which private files to trust.
    write_private(
        home / "login.json",
        {"username": DEFAULT_USERNAME, "password": password},
        replace=False,
    )
    write_private(home / "config.json", {"format": CONFIG_FORMAT}, replace=False)
    write_private(home / "installation.json", value, replace=False)
    return Installation.load(home), True


def user_configuration(installation: Installation) -> dict[str, dict[str, Any]]:
    value = read_json(installation.home / "config.json")
    if value.get("format") != CONFIG_FORMAT or set(value) - {
        "format",
        *SERVICES,
    }:
        raise StandaloneError("STANDALONE_CONFIGURATION_INVALID")
    result: dict[str, dict[str, Any]] = {}
    for service in SERVICES:
        selected = value.get(service, {})
        if not isinstance(selected, dict) or any(
            not isinstance(key, str)
            or key in MANAGED_SETTINGS
            or key.startswith(("_", "object_store_"))
            for key in selected
        ):
            raise StandaloneError("STANDALONE_MANAGED_SETTING_OVERRIDE")
        if service == "api" and any(
            key.startswith(("planning_", "delivery_", "connection"))
            or key in PRESET_KEY_FIELDS
            or key in AZURE_CONFIG_FIELDS
            for key in selected
        ):
            raise StandaloneError("STANDALONE_SERVICE_SETTING_MISPLACED")
        result[service] = selected
    return result


@contextlib.contextmanager
def installation_lock(home: Path) -> Iterator[None]:
    private_directory(home, create=True)
    path = home / "launcher.lock"
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise StandaloneError("STANDALONE_LOCK_INVALID")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StandaloneError("STANDALONE_ALREADY_RUNNING") from None
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    except OSError:
        raise StandaloneError("STANDALONE_LOCK_INVALID") from None
    finally:
        if "descriptor" in locals():
            os.close(descriptor)
