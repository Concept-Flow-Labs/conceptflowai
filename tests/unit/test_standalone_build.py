"""Release assets are complete, public, bounded and usable without Node at installation."""

import importlib.util
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_install_and_lock_accept_python_313_and_newer() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text())

    assert project["requires-python"] == ">=3.13"
    assert lock["requires-python"] == project["requires-python"]


@pytest.fixture
def build(monkeypatch: pytest.MonkeyPatch) -> Any:
    # Hatchling is an isolated build dependency, not an end-user runtime dependency.
    # Tests exercise our resource validator independently of that build framework.
    interface = ModuleType("hatchling.builders.hooks.plugin.interface")

    class Hook:
        def __init__(self, root: str, target_name: str):
            self.root, self.target_name = root, target_name

    interface.BuildHookInterface = Hook  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, interface.__name__, interface)
    spec = importlib.util.spec_from_file_location(
        "conceptflowai_release_hook", ROOT / "hatch_build.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source(tmp_path: Path) -> Path:
    files = {
        "apps/web/dist/index.html": '<script type="module" src="/app/assets/app.js"></script>',
        "apps/web/dist/assets/app.js": 'console.log("compiled public application");',
        "apps/web/dist/assets/THIRD_PARTY_NOTICES.txt": "Fixture public license notice\n",
        "migrations/env.py": "# fixture migration environment\n",
        "migrations/script.py.mako": "# fixture migration template\n",
        "migrations/versions/0001_fixture.py": "revision='fixture_head'\ndown_revision=None\n",
        "src/conceptflowai/api/health.py": "REQUIRED_SCHEMA_REVISION='fixture_head'\n",
        "alembic.ini": (
            "[alembic]\nscript_location = %(here)s/migrations\n"
            "prepend_sys_path = .\npath_separator = os\n"
        ),
        "infra/compose/initdb/010-roles.sql": "-- reviewed role bootstrap\n",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return tmp_path


@pytest.mark.parametrize("target", ["wheel", "sdist"])
def test_release_mapping_bundles_ui_notices_and_exact_migration_resources(
    build: Any, source: Path, target: str
) -> None:
    (source / ".env").write_text("PRIVATE_SENTINEL=not a release asset")
    (source / "PROGRESS.md").write_text("private local status")
    mapping = build.release_files(source, target)
    values = set(mapping.values())
    if target == "wheel":
        assert "conceptflowai/_web/index.html" in values
        assert "conceptflowai/_web/assets/THIRD_PARTY_NOTICES.txt" in values
        assert "conceptflowai/_standalone/migrations/versions/0001_fixture.py" in values
        assert "conceptflowai/_standalone/alembic.ini" in values
        assert "conceptflowai/_standalone/roles.sql" not in values
    else:
        assert "apps/web/dist/index.html" in values
        assert "migrations/versions/0001_fixture.py" in values
        assert "infra/compose/initdb/010-roles.sql" in values
    assert not any(".env" in name or "PROGRESS" in name for name in mapping)


def test_editable_install_does_not_require_frontend_build(build: Any, tmp_path: Path) -> None:
    hook = build.CustomBuildHook(str(tmp_path), "wheel")
    data: dict[str, Any] = {}
    hook.initialize("editable", data)
    assert data == {}
    with pytest.raises(build.ReleaseResourceError, match="Build the frontend"):
        hook.initialize("standard", {})


def test_custom_hook_retains_existing_public_force_includes(build: Any, source: Path) -> None:
    hook = build.CustomBuildHook(str(source), "wheel")
    data = {"force_include": {"existing-schema": "conceptflowai/_contracts/schema.json"}}
    hook.initialize("standard", data)
    assert data["force_include"]["existing-schema"] == "conceptflowai/_contracts/schema.json"
    assert len(data["force_include"]) == 8


@pytest.mark.parametrize(
    "name", [".env", "assets/.env", "assets/debug.js.map", "assets/account.txt", "assets/%2e%2e.js"]
)
def test_private_and_unreviewed_frontend_paths_reject_release(
    build: Any, source: Path, name: str
) -> None:
    path = source / "apps/web/dist" / name
    path.write_text("private or unsupported output")
    with pytest.raises(build.ReleaseResourceError):
        build.release_files(source, "wheel")


@pytest.mark.parametrize("kind", ["file", "directory", "hardlink"])
def test_browser_links_cannot_include_outside_content(build: Any, source: Path, kind: str) -> None:
    outside = source / "outside"
    outside.mkdir()
    secret = outside / "private"
    secret.write_text("PRIVATE_SENTINEL")
    path = source / "apps/web/dist/assets/link.js"
    if kind == "file":
        path.symlink_to(secret)
    elif kind == "hardlink":
        path.hardlink_to(secret)
    else:
        path.symlink_to(outside, target_is_directory=True)
    with pytest.raises(build.ReleaseResourceError):
        build.release_files(source, "sdist")
    assert secret.read_text() == "PRIVATE_SENTINEL"


@pytest.mark.parametrize("kind", ["notices", "script", "index"])
def test_incomplete_frontend_never_produces_a_release_wheel(
    build: Any, source: Path, kind: str
) -> None:
    relative = {
        "notices": "assets/THIRD_PARTY_NOTICES.txt",
        "script": "assets/app.js",
        "index": "index.html",
    }[kind]
    (source / "apps/web/dist" / relative).unlink()
    with pytest.raises(build.ReleaseResourceError):
        build.release_files(source, "wheel")


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/app.js",
        "//example.com/app.js",
        "/app/assets/../app.js",
        "/app/assets/missing.js",
        "/app/assets/app.js?token=private",
    ],
)
def test_frontend_scripts_must_be_bundled_same_origin_resources(
    build: Any, source: Path, url: str
) -> None:
    (source / "apps/web/dist/index.html").write_text(f'<script src="{url}"></script>')
    with pytest.raises(build.ReleaseResourceError):
        build.release_files(source, "wheel")


def test_frontend_per_file_and_total_bounds_fail_closed(
    build: Any, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build, "MAX_WEB_FILE_BYTES", 1)
    with pytest.raises(build.ReleaseResourceError):
        build.browser_files(source)
    monkeypatch.setattr(build, "MAX_WEB_FILE_BYTES", 1024)
    monkeypatch.setattr(build, "MAX_WEB_TOTAL_BYTES", 1)
    with pytest.raises(build.ReleaseResourceError):
        build.browser_files(source)


@pytest.mark.parametrize("change", ["head", "parent", "extra", "private", "missing_env"])
def test_migrations_match_application_head_and_contain_only_reviewed_source(
    build: Any, source: Path, change: str
) -> None:
    versions = source / "migrations/versions"
    if change == "head":
        (source / "src/conceptflowai/api/health.py").write_text(
            "REQUIRED_SCHEMA_REVISION='other'\n"
        )
    elif change == "parent":
        (versions / "0001_fixture.py").write_text(
            "revision='fixture_head'\ndown_revision='missing'\n"
        )
    elif change == "extra":
        (versions / "0002_other.py").write_text("revision='other'\ndown_revision=None\n")
    elif change == "private":
        (versions / ".env").write_text("PRIVATE_SENTINEL")
    else:
        (source / "migrations/env.py").unlink()
    with pytest.raises(build.ReleaseResourceError):
        build.release_files(source, "wheel")


def test_bytecode_is_excluded_but_migration_symlinks_fail(build: Any, source: Path) -> None:
    cache = source / "migrations/__pycache__"
    cache.mkdir()
    (cache / "env.cpython-313.pyc").write_bytes(b"cache")
    assert not any("__pycache__" in key for key in build.release_files(source, "wheel"))
    (source / "migrations/versions/0002_link.py").symlink_to(source / "migrations/env.py")
    with pytest.raises(build.ReleaseResourceError):
        build.release_files(source, "wheel")


def test_alembic_configuration_cannot_ship_a_database_secret(build: Any, source: Path) -> None:
    (source / "alembic.ini").write_text(
        "[alembic]\nscript_location=migrations\nsqlalchemy.url=postgresql://private:password@host/db\n"
    )
    with pytest.raises(build.ReleaseResourceError, match="credentials"):
        build.release_files(source, "wheel")
