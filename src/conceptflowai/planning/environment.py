"""Discover planning credentials and restrictions in the launch directory."""

import errno
import io
import json
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from pydantic import SecretStr
from pydantic_settings import InitSettingsSource

from conceptflowai.planning.provider_presets import AZURE_CONFIG_FIELDS, PRESET_KEY_FIELDS

API_CREDENTIAL_MARKER = "worker-only"
_SHARED_FIELDS = frozenset(
    (
        *PRESET_KEY_FIELDS,
        *AZURE_CONFIG_FIELDS,
        "planning_enabled",
        "planning_external_processing_allowed",
        "planning_external_workspace_denylist",
        "planning_policy_version",
        "planning_daily_tokens",
        "planning_daily_cost_microusd",
        "planning_attempt_tokens",
        "planning_attempt_cost_microusd",
        "planning_max_attempts",
        "planning_max_output_tokens",
        "planning_timeout_seconds",
        "planning_retention_days",
    )
)
_GEMINI_KEYS = ("gemini_api_key", "google_api_key")
_MAX_DOTENV_BYTES = 1_048_576


def _planning_values(source: Mapping[str, str | None], fields: frozenset[str]) -> dict[str, str]:
    return {
        name.lower(): value
        for name, value in source.items()
        if name.lower() in fields and value is not None
    }


def read_dotenv(path: Path) -> Mapping[str, str | None]:
    """Read a bounded regular dotenv file without expanding variables."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}
    except OSError as error:
        if error.errno == errno.ELOOP:
            return {}
        raise
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        return {}
    with os.fdopen(descriptor, "rb") as stream:
        data = stream.read(_MAX_DOTENV_BYTES + 1)
    if len(data) > _MAX_DOTENV_BYTES:
        raise ValueError("The launch directory .env exceeds 1 MiB")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("The launch directory .env must contain UTF-8 text") from None
    return dotenv_values(stream=io.StringIO(content), interpolate=False)


def provider_environment(
    path: Path, *, environ: Mapping[str, str] | None = None, include_providers: bool = False
) -> dict[str, Any]:
    """Only import named settings. Keep dotenv substitutions out of provider credentials."""
    fields = _SHARED_FIELDS | {"planning_providers"} if include_providers else _SHARED_FIELDS
    values = _planning_values(read_dotenv(path), fields)
    overrides = _planning_values(environ or {}, fields)
    if any(overrides.get(name, "").strip() for name in _GEMINI_KEYS):
        for name in _GEMINI_KEYS:
            values.pop(name, None)
    values.update(overrides)
    result: dict[str, Any] = {
        name: value
        for name, value in values.items()
        if name not in PRESET_KEY_FIELDS or (value.strip() and value != API_CREDENTIAL_MARKER)
    }
    if "planning_external_workspace_denylist" in result:
        try:
            result["planning_external_workspace_denylist"] = json.loads(
                result["planning_external_workspace_denylist"]
            )
        except ValueError:
            raise ValueError("PLANNING_EXTERNAL_WORKSPACE_DENYLIST must be a JSON array") from None
    if "planning_providers" in result:
        try:
            providers = json.loads(result["planning_providers"])
        except (ValueError, RecursionError):
            raise ValueError("PLANNING_PROVIDERS must be a JSON array") from None
        if not isinstance(providers, list):
            raise ValueError("PLANNING_PROVIDERS must be a JSON array")
        result["planning_providers"] = providers
    return result


class SharedPlanningDefaults(InitSettingsSource):
    """Supply shared provider credentials and limits after all worker-specific sources."""

    def __call__(self) -> dict[str, Any]:
        try:
            values = provider_environment(Path(".env"))
        except PermissionError:
            # Separately provisioned workers can operate with only their own role file.
            return {}
        return values


class PreserveGeminiCredential(InitSettingsSource):
    """Prevent a lower-priority source from replacing a key via its other spelling."""

    def __call__(self) -> dict[str, Any]:
        for field in _GEMINI_KEYS:
            value = self.current_state.get(field)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if isinstance(value, str) and value.strip():
                # Pydantic preserves values already set above this source. Fill the
                # other spelling so a subsequent .env or secret file cannot supply it.
                return dict.fromkeys(_GEMINI_KEYS)
        return {}
