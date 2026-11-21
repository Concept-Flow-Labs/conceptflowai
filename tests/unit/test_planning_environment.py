"""One-key startup and credential isolation for separate server processes."""

import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import SecretStr, ValidationError

from conceptflowai.config import PlanningWorkerSettings, Settings
from conceptflowai.planning.configuration import ModelPolicy, ProviderPolicy
from conceptflowai.planning.environment import provider_environment
from conceptflowai.planning.provider_types import ProviderError, ProviderProfile
from conceptflowai.planning.service import policy_hash
from conceptflowai.planning.worker import configured_provider

PROJECT = Path(__file__).resolve().parents[2]


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "environ", {})
    (tmp_path / ".env").write_bytes((PROJECT / "infra/env/api.env.example").read_bytes())
    (tmp_path / ".env.planning").write_bytes(
        (PROJECT / "infra/env/planning.env.example").read_bytes()
    )
    return tmp_path


def append(path: Path, settings: str) -> None:
    with path.open("a") as stream:
        stream.write("\n" + settings + "\n")


def test_two_keys_in_root_configure_matching_api_and_worker_models(server: Path) -> None:
    append(server / ".env", "OPENAI_API_KEY=fake-one\nANTHROPIC_API_KEY=fake-two")
    api = Settings()
    worker = PlanningWorkerSettings()
    for settings in (api, worker):
        assert settings.planning_enabled
        choices = {p.id: p for p in settings.provider_policies()}
        assert choices.keys() == {"openai", "anthropic"}
        assert choices["anthropic"].api_key == SecretStr("fake-two")
    assert [policy_hash(p, p.models[0]) for p in api.provider_policies()] == [
        policy_hash(p, p.models[0]) for p in worker.provider_policies()
    ]


def test_worker_uses_role_and_process_over_shared_key(server: Path) -> None:
    append(server / ".env", "MISTRAL_API_KEY=from-shared\nGOOGLE_API_KEY=shared-gemini")
    append(server / ".env.planning", "MISTRAL_API_KEY=from-worker\nGEMINI_API_KEY=role-gemini")
    worker = PlanningWorkerSettings()
    assert worker.mistral_api_key == SecretStr("from-worker")
    assert next(p for p in worker.provider_policies() if p.id == "gemini").api_key == SecretStr(
        "role-gemini"
    )
    with patch.dict(os.environ, {"MISTRAL_API_KEY": "from-process"}):
        assert PlanningWorkerSettings().mistral_api_key == SecretStr("from-process")


@pytest.mark.parametrize(
    ("lower", "higher"),
    [("GEMINI_API_KEY", "GOOGLE_API_KEY"), ("GOOGLE_API_KEY", "GEMINI_API_KEY")],
)
def test_gemini_key_uses_source_precedence_across_both_spellings(
    server: Path, lower: str, higher: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    append(server / ".env", lower + "=shared-key")
    append(server / ".env.planning", higher + "=role-key")
    assert PlanningWorkerSettings().provider_policies()[0].api_key == SecretStr("role-key")
    monkeypatch.setenv(lower, "shell-key")
    assert PlanningWorkerSettings().provider_policies()[0].api_key == SecretStr("shell-key")
    monkeypatch.delenv(lower)
    monkeypatch.setenv(higher, "shell-key")
    assert Settings().provider_policies()[0].api_key == SecretStr("shell-key")
    options: dict[str, Any] = {lower.lower(): SecretStr("init-key")}
    for model in (Settings, PlanningWorkerSettings):
        explicit = model(**options)
        assert explicit.provider_policies()[0].api_key == SecretStr("init-key")
        assert "init-key" not in repr(explicit) + explicit.model_dump_json()


@pytest.mark.parametrize(
    ("google", "gemini", "expected"),
    [("first", "second", "first"), ("  ", "second", "second"), ("first", "", "first")],
)
def test_gemini_selects_first_nonblank_spelling_from_the_same_source(
    server: Path, google: str, gemini: str, expected: str
) -> None:
    variables = f'GOOGLE_API_KEY="{google}"\nGEMINI_API_KEY="{gemini}"'
    append(server / ".env", variables)
    append(server / ".env.planning", variables)
    for model in (Settings, PlanningWorkerSettings):
        (policy,) = model().provider_policies()
        assert policy.api_key == SecretStr(expected)


def test_cloud_denial_ignores_incomplete_azure_preset_and_retains_local_model(server: Path) -> None:
    append(
        server / ".env",
        "AZURE_OPENAI_API_KEY=azure-key\nPLANNING_EXTERNAL_PROCESSING_ALLOWED=false",
    )
    local = ProviderPolicy(
        id="ollama",
        label="Local model",
        profile=ProviderProfile.OLLAMA_CHAT,
        endpoint="http://localhost:11434/api/chat",
        allowed_origins=("http://localhost:11434",),
        allow_local_http=True,
        models=(ModelPolicy(id="local-model", label="Local model"),),
    )
    for model in (Settings, PlanningWorkerSettings):
        assert model().provider_policies() == ()
        assert model(planning_enabled=True, planning_providers=(local,)).provider_policies() == (
            local,
        )


def test_worker_never_inherits_privileged_server_fields(server: Path) -> None:
    append(server / ".env", "PLANNING_DATABASE_URL=invalid-private-url\nPYTHON_NODES_ENABLED=true")
    (server / ".env.planning").write_text("")
    with pytest.raises(ValidationError, match="planning_database_url"):
        PlanningWorkerSettings()
    append(server / ".env.planning", "PLANNING_DATABASE_URL=postgresql://worker@localhost/db")
    assert not PlanningWorkerSettings().python_nodes_enabled


def test_marker_is_api_metadata_and_cannot_dispatch(server: Path) -> None:
    append(server / ".env", "OPENAI_API_KEY=worker-only")
    (advertised,) = Settings().provider_policies()
    with pytest.raises(ProviderError, match="PLANNING_PROVIDER_UNAVAILABLE") as failure:
        configured_provider(advertised)
    assert not failure.value.usage_unknown
    assert PlanningWorkerSettings().provider_policies() == ()


def test_disable_is_honored_with_a_valid_key_in_shared_file(server: Path) -> None:
    append(server / ".env", "XAI_API_KEY=synthetic\nPLANNING_ENABLED=false")
    assert not Settings().planning_enabled
    assert not PlanningWorkerSettings().planning_enabled


def test_explicit_worker_file_does_not_discover_keys_from_working_directory(server: Path) -> None:
    append(server / ".env", "MISTRAL_API_KEY=private-sentinel")
    assert PlanningWorkerSettings(_env_file=server / ".env.planning").provider_policies() == ()
    assert not PlanningWorkerSettings(
        _env_file=None, planning_database_url=SecretStr("postgresql://worker@localhost/db")
    ).planning_enabled


def test_reader_does_not_expand_credentials_or_import_unrelated_values(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "DATABASE_URL=private\nOPENAI_API_KEY=${DATABASE_URL}\n"
        "GOOGLE_API_KEY=from-file\nGROQ_API_KEY=   \nCOHERE_API_KEY=worker-only\n"
        "PLANNING_EXTERNAL_WORKSPACE_DENYLIST=[]\n"
    )
    inherited = provider_environment(path, environ={"GEMINI_API_KEY": "from-shell"})
    assert inherited == {
        "openai_api_key": "${DATABASE_URL}",
        "gemini_api_key": "from-shell",
        "planning_external_workspace_denylist": [],
    }


def test_invalid_shared_denylist_fails_without_exposing_its_contents(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("PLANNING_EXTERNAL_WORKSPACE_DENYLIST=private-sentinel")
    with pytest.raises(ValueError, match="PLANNING_EXTERNAL_WORKSPACE_DENYLIST") as error:
        provider_environment(path)
    assert "private-sentinel" not in str(error.value)


def test_discovery_reads_only_a_regular_env_file_in_the_launch_directory(tmp_path: Path) -> None:
    parent = tmp_path / ".env"
    parent.write_text("OPENAI_API_KEY=parent-key")
    folder = tmp_path / "workspace"
    folder.mkdir()
    path = folder / ".env"
    assert provider_environment(path) == {}
    path.symlink_to(parent)
    assert provider_environment(path) == {}
    path.unlink()
    path.mkdir()
    assert provider_environment(path) == {}
    path.rmdir()
    os.mkfifo(path)
    assert provider_environment(path) == {}


def test_oversized_dotenv_fails_without_reading_or_echoing_its_contents(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("OPENAI_API_KEY=private-sentinel\n" + "#" * 1_048_576)
    with pytest.raises(ValueError, match="exceeds 1 MiB") as error:
        provider_environment(path)
    assert "private-sentinel" not in str(error.value)
