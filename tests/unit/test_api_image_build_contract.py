"""The noneditable API image build receives every required release resource."""

import shlex
import tomllib
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "infra/images/api.Dockerfile"


def stage_instructions(name: str | None = None) -> list[tuple[str, list[str]]]:
    stages = DOCKERFILE.read_text().replace("\\\n", " ").split("\nFROM ")[1:]
    stage = (
        stages[-1]
        if name is None
        else next(stage for stage in stages if stage.splitlines()[0].endswith(f" AS {name}"))
    )
    result: list[tuple[str, list[str]]] = []
    for line in stage.splitlines()[1:]:
        tokens = shlex.split(line, comments=True)
        if tokens:
            result.append((tokens[0], tokens[1:]))
    return result


def copied_paths(
    instructions: list[tuple[str, list[str]]],
) -> dict[PurePosixPath, tuple[str | None, str]]:
    result: dict[PurePosixPath, tuple[str | None, str]] = {}
    for command, arguments in instructions:
        if command != "COPY":
            continue
        stage = next(
            (arg.removeprefix("--from=") for arg in arguments if arg.startswith("--from=")), None
        )
        sources = [arg for arg in arguments[:-1] if not arg.startswith("--")]
        target = PurePosixPath("/app") / arguments[-1]
        for source in sources:
            destination = (
                target / PurePosixPath(source).name
                if len(sources) > 1 or arguments[-1].endswith("/")
                else target
            )
            result[destination] = stage, source
    return result


def test_noneditable_image_install_has_release_hook_and_bootstrap_inputs_first() -> None:
    instructions = stage_instructions()
    install = next(
        index
        for index, (command, args) in enumerate(instructions)
        if command == "RUN" and args[:2] == ["uv", "sync"]
    )
    assert {"--locked", "--no-dev", "--no-editable"} <= set(instructions[install][1])
    copied = copied_paths(instructions[:install])
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    hook = project["tool"]["hatch"]["build"]["hooks"]["custom"]["path"]
    for source in (
        hook,
        "pyproject.toml",
        "uv.lock",
        "README.md",
        "LICENSE",
        "alembic.ini",
        "migrations",
        "src",
        "packages",
        "infra/compose/initdb/010-roles.sql",
    ):
        assert (ROOT / source).exists(), source
        assert copied[PurePosixPath("/app") / source] == (None, source)
    assert copied[PurePosixPath("/app/apps/web/dist")] == (
        "web-build",
        "/app/apps/web/dist",
    )


def test_image_preserves_the_server_static_assets_directory() -> None:
    instructions = stage_instructions()
    environment = {
        key: value
        for command, arguments in instructions
        if command == "ENV"
        for item in arguments
        for key, separator, value in [item.partition("=")]
        if separator
    }
    assets = PurePosixPath(environment["WEB_ASSETS_DIRECTORY"])
    assert assets == PurePosixPath("/app/web")
    assert copied_paths(instructions)[assets] == ("web-build", "/app/apps/web/dist")


def test_web_build_has_the_connector_catalog_for_typescript() -> None:
    instructions = stage_instructions("web-build")
    build = instructions.index(("RUN", ["pnpm", "build:web"]))
    source = "src/conceptflowai/connectors/assets/catalog.v1.json"
    assert copied_paths(instructions[:build])[PurePosixPath("/app") / source] == (None, source)
