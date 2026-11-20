import os
import re
import shutil
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from conceptflowai import local_environment as environment
from conceptflowai.config import PlanningWorkerSettings, Settings
from conceptflowai.planning.service import policy_hash

PROJECT = Path(__file__).resolve().parents[2]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    templates = tmp_path / "infra" / "env"
    templates.mkdir(parents=True)
    for service in (*environment.SERVICE_FILES, "scheduler"):
        source = (
            tmp_path / ".env.sample" if service == "api" else templates / (service + ".env.example")
        )
        source.write_bytes(("FIXTURE_ROLE=" + service + "\n").encode())
    return tmp_path


def assert_no_temporary_files(root: Path) -> None:
    assert list(root.glob(".env.init-*")) == []


def private_environment_files(root: Path) -> list[str]:
    return sorted(path.name for path in root.glob(".env*") if path.name != ".env.sample")


@pytest.mark.parametrize(
    ("sample", "settings"),
    [
        (PROJECT / ".env.sample", Settings),
        (PROJECT / "infra/env/planning.env.example", PlanningWorkerSettings),
    ],
)
def test_sample_lists_each_supported_setting_once(
    sample: Path, settings: type[Settings] | type[PlanningWorkerSettings]
) -> None:
    keys = re.findall(r"^(?:# *)?([A-Z][A-Z_0-9]*)=", sample.read_text(), re.MULTILINE)
    expected = [
        str(field.validation_alias or name).upper() for name, field in settings.model_fields.items()
    ]
    assert sorted(keys) == sorted(expected)


def test_initialization_copies_public_templates_with_planning_disabled(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = root / ".env.sample"
    planning_sample = root / "infra/env/planning.env.example"
    shutil.copyfile(PROJECT / ".env.sample", sample)
    shutil.copyfile(PROJECT / "infra/env/planning.env.example", planning_sample)
    assert (PROJECT / "infra/env/api.env.example").read_bytes() == sample.read_bytes()
    environment.initialize_local_environment(root, ["api", "planning"])
    assert (root / ".env").read_bytes() == sample.read_bytes()
    assert (root / ".env.planning").read_bytes() == planning_sample.read_bytes()
    monkeypatch.chdir(root)
    with patch.dict(os.environ, clear=True):
        api = Settings()
        worker = PlanningWorkerSettings()
    assert api.artifacts_enabled and api.report_nodes_enabled
    for role in (api, worker):
        assert not role.planning_enabled and role.openai_api_key is None
        assert role.provider_policies() == ()


def test_openai_api_marker_matches_the_private_worker_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api_sample = (PROJECT / ".env.sample").read_text()
    worker_sample = (PROJECT / "infra/env/planning.env.example").read_text()
    (tmp_path / ".env").write_text(
        api_sample.replace("PLANNING_ENABLED=false", "PLANNING_ENABLED=true").replace(
            "# OPENAI_API_KEY=worker-only", "OPENAI_API_KEY=worker-only"
        )
    )
    (tmp_path / ".env.planning").write_text(
        worker_sample.replace("PLANNING_ENABLED=false", "PLANNING_ENABLED=true").replace(
            "# OPENAI_API_KEY=", "OPENAI_API_KEY=synthetic-worker-key"
        )
    )
    monkeypatch.chdir(tmp_path)
    with patch.dict(os.environ, clear=True):
        (api_provider,) = Settings().provider_policies()
        (worker_provider,) = PlanningWorkerSettings().provider_policies()
    assert api_provider.id == worker_provider.id == "openai"
    assert api_provider.api_key != worker_provider.api_key
    assert policy_hash(api_provider, api_provider.models[0]) == policy_hash(
        worker_provider, worker_provider.models[0]
    )


def test_default_initialization_creates_only_four_separate_core_files(root: Path) -> None:
    result = environment.initialize_local_environment(root)
    assert result.created == (".env", ".env.migrations", ".env.artifacts", ".env.runtime")
    assert result.preserved == ()
    for service in environment.CORE_SERVICES:
        destination = root / environment.SERVICE_FILES[service]
        assert destination.read_bytes() == ("FIXTURE_ROLE=" + service + "\n").encode()
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert private_environment_files(root) == sorted(result.created)
    assert_no_temporary_files(root)


def test_requested_optional_services_have_canonical_order_and_no_implicit_services(
    root: Path,
) -> None:
    result = environment.initialize_local_environment(root, ["operations", "planning", "api"])
    assert result.created == (".env", ".env.planning", ".env.operations")
    assert private_environment_files(root) == sorted(result.created)


def test_all_explicit_services_are_supported_without_scheduler(root: Path) -> None:
    result = environment.initialize_local_environment(root, tuple(environment.SERVICE_FILES))
    assert result.created == tuple(environment.SERVICE_FILES.values())
    assert not (root / ".env.scheduler").exists()


def test_existing_regular_file_is_not_read_or_modified(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = root / ".env"
    destination.write_bytes(b"private existing bytes\n")
    destination.chmod(0o640)
    original_open = os.open

    def public_or_temporary_open(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        assert Path(os.fsdecode(path)) != destination
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", public_or_temporary_open)
    result = environment.initialize_local_environment(root)
    assert result.preserved == (".env",)
    assert result.created == (".env.migrations", ".env.artifacts", ".env.runtime")
    assert destination.read_bytes() == b"private existing bytes\n"
    assert stat.S_IMODE(destination.stat().st_mode) == 0o640


def test_existing_files_do_not_require_templates(root: Path) -> None:
    destination = root / ".env"
    destination.write_bytes(b"preserve")
    (root / ".env.sample").unlink()
    assert environment.initialize_local_environment(root, ["api"]).preserved == (".env",)


@pytest.mark.parametrize("kind", ["symlink", "broken_symlink", "directory"])
def test_unsafe_destination_is_rejected_before_any_config_is_created(root: Path, kind: str) -> None:
    destination = root / ".env.artifacts"
    if kind == "directory":
        destination.mkdir()
    else:
        outside = root / "preserve-existing"
        if kind == "symlink":
            outside.write_bytes(b"keep")
        destination.symlink_to(outside)
    with pytest.raises(environment.LocalEnvironmentError, match="regular files"):
        environment.initialize_local_environment(root)
    assert not (root / ".env").exists()
    assert not (root / ".env.migrations").exists()
    assert_no_temporary_files(root)


def test_symlink_project_directory_is_rejected(root: Path) -> None:
    link = root / "project-link"
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(environment.LocalEnvironmentError, match="project directory"):
        environment.initialize_local_environment(link)


@pytest.mark.parametrize(
    "template", [".env.sample", "infra/env/artifacts.env.example", "infra/env/runtime.env.example"]
)
def test_missing_template_preflight_leaves_no_created_or_temporary_files(
    root: Path, template: str
) -> None:
    (root / template).unlink()
    with pytest.raises(environment.LocalEnvironmentError, match="templates are unavailable"):
        environment.initialize_local_environment(root)
    assert private_environment_files(root) == []


@pytest.mark.parametrize("kind", ["symlink", "directory", "empty"])
@pytest.mark.parametrize("template", [".env.sample", "infra/env/artifacts.env.example"])
def test_unsafe_or_empty_public_template_is_rejected(root: Path, kind: str, template: str) -> None:
    source = root / template
    source.unlink()
    if kind == "symlink":
        source.symlink_to(root / "infra/env/runtime.env.example")
    elif kind == "directory":
        source.mkdir()
    else:
        source.write_bytes(b"")
    with pytest.raises(environment.LocalEnvironmentError, match="templates"):
        environment.initialize_local_environment(root)
    assert private_environment_files(root) == []


@pytest.mark.parametrize(
    "services",
    [
        [],
        ["api", "api"],
        ["unknown"],
        ["../api"],
        ["API"],
        "api",
        b"api",
        [None],
        {"api"},
        {"api": "value"},
        42,
    ],
)
def test_ambiguous_or_unsupported_service_input_is_rejected_without_writes(
    root: Path, services: Any
) -> None:
    with pytest.raises(environment.LocalEnvironmentError, match="service names"):
        environment.initialize_local_environment(root, cast(Sequence[str], services))
    assert private_environment_files(root) == []


def test_scheduler_requires_its_generated_credential_setup(root: Path) -> None:
    with pytest.raises(environment.LocalEnvironmentError, match="make scheduler-setup"):
        environment.initialize_local_environment(root, ["api", "scheduler"])
    assert private_environment_files(root) == []


def test_concurrent_regular_file_is_preserved_without_overwriting(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_link = os.link

    def raced_link(source: Path, destination: Path, *, follow_symlinks: bool) -> None:
        if destination.name == ".env":
            destination.write_bytes(b"concurrent private value")
            destination.chmod(0o644)
        original_link(source, destination, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(os, "link", raced_link)
    result = environment.initialize_local_environment(root)
    assert result.preserved == (".env",)
    assert (root / ".env").read_bytes() == b"concurrent private value"
    assert stat.S_IMODE((root / ".env").stat().st_mode) == 0o644
    assert_no_temporary_files(root)


def test_link_failure_removes_all_staged_temporary_files(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failure(source: Path, destination: Path, *, follow_symlinks: bool) -> None:
        raise OSError("private diagnostic never returned")

    monkeypatch.setattr(os, "link", failure)
    with pytest.raises(environment.LocalEnvironmentError, match="existing files were not replaced"):
        environment.initialize_local_environment(root)
    assert private_environment_files(root) == []


def test_cli_prints_only_created_and_preserved_filenames(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(root)
    (root / ".env").write_text("private sentinel")
    assert environment.main([]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert "Preserved .env" in output.out and "Created .env.runtime" in output.out
    assert "private sentinel" not in output.out and "FIXTURE_ROLE" not in output.out


@pytest.mark.parametrize("arguments", [["scheduler"], ["private-sentinel"], ["--private-sentinel"]])
def test_cli_expected_failures_do_not_echo_arbitrary_inputs(
    root: Path,
    arguments: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(root)
    assert environment.main(arguments) == 2
    output = capsys.readouterr()
    assert "private-sentinel" not in output.err
    assert output.out == ""
    assert private_environment_files(root) == []


def test_cli_unexpected_failure_has_a_fixed_safe_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failure(
        root: Path, services: Sequence[str] | None = None
    ) -> environment.LocalEnvironmentResult:
        raise RuntimeError("private provider key and database URL")

    monkeypatch.setattr(environment, "initialize_local_environment", failure)
    assert environment.main([]) == 1
    output = capsys.readouterr()
    assert "private provider key" not in output.err
    assert "no values were printed" in output.err
