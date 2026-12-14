"""Verify repository links and executable examples in the public guides."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from conceptflowai.planning.configuration import ProviderPolicy
from conceptflowai.planning.environment import provider_environment

ROOT = Path(__file__).resolve().parents[2]
GUIDES = sorted(
    [
        Path("README.md"),
        Path("infra/testing/README.md"),
        Path("packages/workflow-schema/README.md"),
        *(path.relative_to(ROOT) for path in (ROOT / "docs").glob("*.md")),
        *(path.relative_to(ROOT) for path in (ROOT / "docs/operations").glob("*.md")),
    ]
)
FENCE = re.compile(r"^```(\w*)[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)
LINK = re.compile(r"\]\(([^)\s]+)\)")
HEADING = re.compile(r"^#{1,6} (.+)$", re.MULTILINE)


def headings(path: Path) -> set[str]:
    # The guides use ATX headings and GitHub's generated anchors.
    prose = FENCE.sub("", path.read_text(encoding="utf-8"))
    anchors: set[str] = set()
    for heading in HEADING.findall(prose):
        base = re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
        anchor = base
        suffix = 0
        while anchor in anchors:
            suffix += 1
            anchor = f"{base}-{suffix}"
        anchors.add(anchor)
    return anchors


@pytest.mark.parametrize("guide", GUIDES, ids=str)
def test_repository_links_resolve(guide: Path) -> None:
    document = ROOT / guide
    prose = FENCE.sub("", document.read_text(encoding="utf-8"))
    for href in LINK.findall(prose):
        url = urlsplit(href)
        if url.scheme or url.netloc:
            continue
        target = document.parent / unquote(url.path) if url.path else document
        assert target.exists(), f"{guide}: missing target for {href}"
        if url.fragment and target.suffix == ".md":
            assert unquote(url.fragment) in headings(target), f"{guide}: missing anchor for {href}"


@pytest.mark.parametrize("guide", GUIDES, ids=str)
def test_code_examples_have_valid_syntax(guide: Path) -> None:
    document = (ROOT / guide).read_text(encoding="utf-8")
    for match in FENCE.finditer(document):
        language, source = match.groups()
        line = document.count("\n", 0, match.start()) + 1
        description = f"{guide}:{line}"
        if language == "sh":
            parsed = subprocess.run(
                ["bash", "-n"], input=source, text=True, capture_output=True, timeout=5
            )
            assert parsed.returncode == 0, f"{description}: {parsed.stderr}"
        elif language == "json":
            try:
                json.loads(source)
            except json.JSONDecodeError as error:
                pytest.fail(f"{description}: {error}")
        elif language == "python":
            compile(source, description, "exec")


@pytest.mark.parametrize(
    ("tools", "override", "expected"),
    [
        (("corepack",), None, ("corepack", "pnpm ")),
        (("pnpm",), None, ("pnpm", "")),
        (("corepack", "pnpm"), "pnpm", ("pnpm", "")),
    ],
)
def test_documented_web_commands_use_an_available_package_manager(
    tmp_path: Path, tools: tuple[str, ...], override: str | None, expected: tuple[str, str]
) -> None:
    make = shutil.which("make")
    if make is None:
        pytest.skip("Make is required for the documented contributor commands")
    for tool in ("node", *tools):
        executable = tmp_path / tool
        executable.write_text('#!/bin/sh\nprintf "called %s [%s]\\n" "${0##*/}" "$*"\n')
        executable.chmod(0o755)
    command = [make, "bootstrap-node", "native-web"]
    if override is not None:
        command.append(f"PNPM={override}")
    result = subprocess.run(
        command, cwd=ROOT, env={"PATH": str(tmp_path)}, capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    executable_name, prefix = expected
    assert f"called {executable_name} [{prefix}install --frozen-lockfile]" in result.stdout
    assert (
        f"called {executable_name} [{prefix}--filter @conceptflowai/web dev --port 8000]"
        in result.stdout
    )


def test_documented_python_workflow_compiles_and_validates(tmp_path: Path) -> None:
    guide = (ROOT / "docs/workflows.md").read_text(encoding="utf-8")
    (source,) = [
        source
        for language, source in FENCE.findall(guide)
        if language == "python" and "from conceptflowai.sdk import Workflow" in source
    ]
    (tmp_path / "workflow.py").write_text(source, encoding="utf-8")
    launcher = [sys.executable, "-I", "-m", "conceptflowai.standalone.cli", "workflow"]
    with (tmp_path / "workflow.json").open("w", encoding="utf-8") as output:
        subprocess.run(
            [*launcher, "compile", "workflow.py"],
            cwd=tmp_path,
            stdout=output,
            check=True,
            timeout=15,
        )
    validation = subprocess.check_output(
        [*launcher, "validate", "workflow.json"], cwd=tmp_path, timeout=15
    )
    assert json.loads(validation) == {"valid": True, "issues": []}


def test_documented_custom_models_load_from_dotenv(tmp_path: Path) -> None:
    guide = (ROOT / "docs/operations/local-release.md").read_text(encoding="utf-8")
    (source,) = [
        source
        for language, source in FENCE.findall(guide)
        if language == "dotenv" and "PLANNING_PROVIDERS=" in source
    ]
    env_file = tmp_path / ".env"
    env_file.write_text(source, encoding="utf-8")
    settings = provider_environment(env_file, include_providers=True)
    assert settings["planning_enabled"] == "true"
    (policy,) = map(ProviderPolicy.model_validate, settings["planning_providers"])
    assert [model.id for model in policy.models] == ["model-a", "model-b"]
