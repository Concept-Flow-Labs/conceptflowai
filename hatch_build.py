"""Package the verified browser build and native bootstrap data without runtime build tools."""

from __future__ import annotations

import ast
import os
import re
import stat
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

MAX_WEB_FILES = 512
MAX_WEB_FILE_BYTES = 20 * 1024 * 1024
MAX_WEB_TOTAL_BYTES = 100 * 1024 * 1024
WEB_SUFFIXES = frozenset(
    {".js", ".css", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".woff", ".woff2", ".ico"}
)


class ReleaseResourceError(ValueError):
    """Public build guidance, without file contents or private configuration."""


class _AssetReferences(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.references: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "script" and values.get("src"):
            self.references.append(str(values["src"]))
        if (
            tag == "link"
            and values.get("rel") in {"stylesheet", "modulepreload"}
            and values.get("href")
        ):
            self.references.append(str(values["href"]))


def _regular(path: Path, max_bytes: int) -> int:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= max_bytes:
        raise ReleaseResourceError("Release resources must be bounded regular files without links.")
    return info.st_size


def _walk(root: Path, *, skip_cache: bool = False) -> list[Path]:
    if root.is_symlink() or not root.is_dir():
        raise ReleaseResourceError("Required release resource directory is unavailable.")
    result: list[Path] = []
    for parent, directories, filenames in os.walk(root, followlinks=False):
        parent_path = Path(parent)
        for name in [*directories, *filenames]:
            if (parent_path / name).is_symlink():
                raise ReleaseResourceError("Release resources cannot contain symbolic links.")
        if skip_cache:
            directories[:] = [name for name in directories if name != "__pycache__"]
        if any(name.startswith(".") for name in directories):
            raise ReleaseResourceError("Release resources cannot contain private directories.")
        result.extend(parent_path / name for name in filenames)
    return sorted(result)


def browser_files(root: Path) -> list[Path]:
    directory = root / "apps/web/dist"
    if not directory.is_dir():
        raise ReleaseResourceError(
            "Build the frontend with 'pnpm --filter @conceptflowai/web build' "
            "before creating a release wheel or source distribution."
        )
    paths = _walk(directory)
    if not 3 <= len(paths) <= MAX_WEB_FILES:
        raise ReleaseResourceError("The release browser build has an invalid file count.")
    total = 0
    for path in paths:
        relative = path.relative_to(directory)
        if any(
            part.startswith(".") or re.fullmatch(r"[A-Za-z0-9_.-]+", part) is None
            for part in relative.parts
        ) or not (
            relative == Path("index.html")
            or relative == Path("assets/THIRD_PARTY_NOTICES.txt")
            or relative.parts[0] == "assets"
            and path.suffix in WEB_SUFFIXES
        ):
            raise ReleaseResourceError("The browser build contains an unsupported release path.")
        total += _regular(path, MAX_WEB_FILE_BYTES)
    if total > MAX_WEB_TOTAL_BYTES:
        raise ReleaseResourceError("The browser build exceeds the release size bound.")
    index = directory / "index.html"
    notices = directory / "assets/THIRD_PARTY_NOTICES.txt"
    if index not in paths or notices not in paths:
        raise ReleaseResourceError(
            "The browser build must include index.html and third-party notices."
        )
    parser = _AssetReferences()
    parser.feed(index.read_text(encoding="utf-8"))
    if not parser.references or not any(ref.endswith(".js") for ref in parser.references):
        raise ReleaseResourceError("The browser build has no compiled application script.")
    for reference in parser.references:
        url = urlsplit(reference)
        prefix = "/app/assets/"
        if url.scheme or url.netloc or url.query or url.fragment or not url.path.startswith(prefix):
            raise ReleaseResourceError(
                "The browser build must use bundled same-origin application assets."
            )
        relative = PurePosixPath("assets") / url.path.removeprefix(prefix)
        if (
            any(part in {".", ".."} for part in relative.parts)
            or directory / str(relative) not in paths
        ):
            raise ReleaseResourceError("The browser build references a missing or invalid asset.")
    return paths


def _assignments(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and target.id in {"revision", "down_revision", "REQUIRED_SCHEMA_REVISION"}
                and value is not None
            ):
                result[target.id] = ast.literal_eval(value)
    return result


def migration_files(root: Path) -> list[Path]:
    directory = root / "migrations"
    paths = _walk(directory, skip_cache=True)
    if not 3 <= len(paths) <= 512:
        raise ReleaseResourceError("The release migration chain is unavailable or oversized.")
    revisions: dict[str, str | None] = {}
    for path in paths:
        relative = path.relative_to(directory)
        if relative not in {Path("env.py"), Path("script.py.mako")} and not (
            len(relative.parts) == 2
            and relative.parts[0] == "versions"
            and re.fullmatch(r"[0-9]{4}_[a-z0-9_]+\.py", relative.name)
        ):
            raise ReleaseResourceError("The migration tree contains an unsupported release path.")
        _regular(path, 2 * 1024 * 1024)
        if relative.parts[0] == "versions":
            fields = _assignments(path)
            revision, parent = fields.get("revision"), fields.get("down_revision")
            if (
                not isinstance(revision, str)
                or parent is not None
                and not isinstance(parent, str)
                or revision in revisions
            ):
                raise ReleaseResourceError("The release migration chain is malformed.")
            revisions[revision] = parent
    if directory / "env.py" not in paths or directory / "script.py.mako" not in paths:
        raise ReleaseResourceError("The release migration environment is incomplete.")
    expected = _assignments(root / "src/conceptflowai/api/health.py").get(
        "REQUIRED_SCHEMA_REVISION"
    )
    heads = set(revisions) - {parent for parent in revisions.values() if parent is not None}
    if heads != {expected}:
        raise ReleaseResourceError(
            "The packaged migration head does not match application readiness."
        )
    visited: set[str] = set()
    current = expected
    while current is not None:
        if current in visited or current not in revisions:
            raise ReleaseResourceError("The release migration chain is incomplete or cyclic.")
        visited.add(current)
        current = revisions[current]
    if visited != set(revisions):
        raise ReleaseResourceError("The release migration chain contains disconnected revisions.")
    return paths


def release_files(root: Path, target: str) -> dict[str, str]:
    if target not in {"wheel", "sdist"}:
        raise ReleaseResourceError("Unsupported release build target.")
    mapping: dict[str, str] = {}
    for path in browser_files(root):
        relative = path.relative_to(root / "apps/web/dist")
        destination = (
            Path("conceptflowai/_web") / relative if target == "wheel" else path.relative_to(root)
        )
        mapping[str(path)] = destination.as_posix()
    for path in migration_files(root):
        relative = path.relative_to(root / "migrations")
        destination = (
            Path("conceptflowai/_standalone/migrations") / relative
            if target == "wheel"
            else path.relative_to(root)
        )
        mapping[str(path)] = destination.as_posix()
    for relative in ("alembic.ini", "infra/compose/initdb/010-roles.sql"):
        if target == "wheel" and relative != "alembic.ini":
            continue
        path = root / relative
        _regular(path, 1024 * 1024)
        destination = "conceptflowai/_standalone/alembic.ini" if target == "wheel" else relative
        mapping[str(path)] = destination
    import configparser

    config = configparser.ConfigParser(interpolation=None)
    config.read(root / "alembic.ini", encoding="utf-8")
    if config.sections() != ["alembic"] or set(config["alembic"]) - {
        "script_location",
        "prepend_sys_path",
        "path_separator",
        "version_path_separator",
    }:
        raise ReleaseResourceError(
            "Release Alembic configuration must not contain environment credentials."
        )
    return mapping


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        # Editable checkout installs retain the documented frontend development
        # workflow. Published wheels and source archives always carry a built UI.
        if version == "editable":
            return
        mapping = release_files(Path(self.root).resolve(), self.target_name)
        includes = build_data.setdefault("force_include", {})
        if not isinstance(includes, dict):
            raise ReleaseResourceError("Release force-include configuration must be a mapping.")
        includes.update(mapping)
