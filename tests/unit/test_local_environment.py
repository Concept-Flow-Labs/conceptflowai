import os
import shutil
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from conceptflowai import local_environment as environment
from conceptflowai.config import Settings


@pytest.fixture
def root(tmp_path: Path) -> Path:
    templates = tmp_path / "infra" / "env"
    templates.mkdir(parents=True)
    for service in (*environment.SERVICE_FILES, "scheduler"):
        (templates / (service + ".env.example")).write_bytes(
            ("FIXTURE_ROLE=" + service + "\n").encode()
        )
    return tmp_path


def assert_no_temporary_files(root: Path) -> None:
    assert list(root.glob(".env.init-*")) == []


def test_root_sample_loads_the_same_api_settings_as_env_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Path(__file__).resolve().parents[2]
    monkeypatch.chdir(tmp_path)
    shutil.copyfile(project / ".env.sample", tmp_path / ".env")
    with patch.dict(os.environ, clear=True):
        manual = Settings()
        detailed = Settings(_env_file=project / "infra/env/api.env.example")
    assert manual == detailed
    assert manual.artifacts_enabled and manual.report_nodes_enabled
    assert not manual.planning_enabled and manual.openai_api_key is None


def test_default_initialization_creates_only_four_separate_core_files(root: Path) -> None:
    result = environment.initialize_local_environment(root)
    assert result.created == (".env", ".env.migrations", ".env.artifacts", ".env.runtime")
    assert result.preserved == ()
    for service in environment.CORE_SERVICES:
        destination = root / environment.SERVICE_FILES[service]
        assert destination.read_bytes() == ("FIXTURE_ROLE=" + service + "\n").encode()
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert sorted(path.name for path in root.glob(".env*")) == sorted(result.created)
    assert_no_temporary_files(root)


def test_requested_optional_services_have_canonical_order_and_no_implicit_services(
    root: Path,
) -> None:
    result = environment.initialize_local_environment(root, ["operations", "planning", "api"])
    assert result.created == (".env", ".env.planning", ".env.operations")
    assert sorted(path.name for path in root.glob(".env*")) == sorted(result.created)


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
    (root / "infra/env/api.env.example").unlink()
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


@pytest.mark.parametrize("service", ["api", "artifacts", "runtime"])
def test_missing_template_preflight_leaves_no_created_or_temporary_files(
    root: Path, service: str
) -> None:
    (root / "infra/env" / (service + ".env.example")).unlink()
    with pytest.raises(environment.LocalEnvironmentError, match="templates are unavailable"):
        environment.initialize_local_environment(root)
    assert list(root.glob(".env*")) == []


@pytest.mark.parametrize("kind", ["symlink", "directory", "empty"])
def test_unsafe_or_empty_public_template_is_rejected(root: Path, kind: str) -> None:
    source = root / "infra/env/artifacts.env.example"
    source.unlink()
    if kind == "symlink":
        source.symlink_to(root / "infra/env/api.env.example")
    elif kind == "directory":
        source.mkdir()
    else:
        source.write_bytes(b"")
    with pytest.raises(environment.LocalEnvironmentError, match="templates"):
        environment.initialize_local_environment(root)
    assert list(root.glob(".env*")) == []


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
    assert list(root.glob(".env*")) == []


def test_scheduler_requires_its_generated_credential_setup(root: Path) -> None:
    with pytest.raises(environment.LocalEnvironmentError, match="make scheduler-setup"):
        environment.initialize_local_environment(root, ["api", "scheduler"])
    assert list(root.glob(".env*")) == []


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
    assert list(root.glob(".env*")) == []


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
    assert list(root.glob(".env*")) == []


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
