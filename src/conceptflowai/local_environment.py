"""Create separate local role configurations without replacing existing files."""

import argparse
import os
import stat
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

CORE_SERVICES = ("api", "migrations", "artifacts", "runtime")
SERVICE_FILES = {
    "api": ".env",
    "migrations": ".env.migrations",
    "artifacts": ".env.artifacts",
    "runtime": ".env.runtime",
    "planning": ".env.planning",
    "delivery": ".env.delivery",
    "connections": ".env.connections",
    "connectors": ".env.connectors",
    "operations": ".env.operations",
}


class LocalEnvironmentError(ValueError):
    """Fixed public setup guidance without configuration contents."""


@dataclass(frozen=True)
class LocalEnvironmentResult:
    created: tuple[str, ...]
    preserved: tuple[str, ...]


def _selected_services(services: Sequence[str] | None) -> tuple[str, ...]:
    if services is None:
        return CORE_SERVICES
    if not isinstance(services, Sequence) or isinstance(services, (str, bytes)) or not services:
        raise LocalEnvironmentError("Select one or more supported service names.")
    if any(not isinstance(service, str) for service in services):
        raise LocalEnvironmentError("Select one or more supported service names.")
    if "scheduler" in services:
        raise LocalEnvironmentError("Use make scheduler-setup to create scheduler configuration.")
    if len(services) != len(set(services)) or any(
        service not in SERVICE_FILES for service in services
    ):
        raise LocalEnvironmentError("Select distinct supported service names only.")
    return tuple(service for service in SERVICE_FILES if service in services)


def _existing_regular_file(path: Path) -> bool:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise LocalEnvironmentError(
            "Local environment destinations must be regular files; "
            "symlinks and directories are refused."
        )
    return True


def _template_bytes(root: Path, service: str) -> bytes:
    if service == "api":
        source = root / ".env.sample"
    else:
        directory = root / "infra" / "env"
        if any(path.is_symlink() or not path.is_dir() for path in (root / "infra", directory)):
            raise LocalEnvironmentError("Required local environment templates are unavailable.")
        source = directory / (service + ".env.example")
    if source.is_symlink() or not source.is_file():
        raise LocalEnvironmentError("Required local environment templates are unavailable.")
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise LocalEnvironmentError("Required local environment templates are unavailable.")
        content = stream.read()
    if not content:
        raise LocalEnvironmentError("Required local environment templates must not be empty.")
    return content


def _remove_temporary_files(paths: Sequence[Path]) -> None:
    failed = False
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            failed = True
    if failed:
        raise LocalEnvironmentError("Could not remove all private setup temporary files.")


def initialize_local_environment(
    root: Path, services: Sequence[str] | None = None
) -> LocalEnvironmentResult:
    """Create missing role files atomically; inspect existing files without reading them."""
    selected = _selected_services(services)
    if ".." in root.parts or root.is_symlink() or not root.is_dir():
        raise LocalEnvironmentError("Use an existing local project directory without symlinks.")
    root = root.absolute()
    temporary_files: list[Path] = []
    created: set[str] = set()
    preserved: set[str] = set()
    try:
        pending = []
        # Preflight all destinations and public templates before creating anything.
        for service in selected:
            filename = SERVICE_FILES[service]
            if _existing_regular_file(root / filename):
                preserved.add(filename)
            else:
                pending.append((filename, _template_bytes(root, service)))
        staged = []
        for filename, content in pending:
            descriptor, temporary_name = tempfile.mkstemp(prefix=".env.init-", dir=root)
            temporary = Path(temporary_name)
            temporary_files.append(temporary)
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            staged.append((filename, temporary))
        for filename, temporary in staged:
            destination = root / filename
            try:
                os.link(temporary, destination, follow_symlinks=False)
            except FileExistsError:
                # A concurrently created regular file belongs to its creator.
                if not _existing_regular_file(destination):
                    raise LocalEnvironmentError(
                        "Local configuration changed; retry initialization."
                    ) from None
                preserved.add(filename)
            else:
                created.add(filename)
    except OSError:
        raise LocalEnvironmentError(
            "Local environment initialization failed; existing files were not replaced."
        ) from None
    finally:
        _remove_temporary_files(temporary_files)
    names = tuple(SERVICE_FILES[service] for service in selected)
    return LocalEnvironmentResult(
        created=tuple(name for name in names if name in created),
        preserved=tuple(name for name in names if name in preserved),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("services", nargs="*", metavar="SERVICE")
    arguments, unknown = parser.parse_known_args(argv)
    if unknown:
        print("Specify supported service names only.", file=sys.stderr)
        return 2
    try:
        result = initialize_local_environment(Path.cwd(), arguments.services or None)
    except LocalEnvironmentError as error:
        print(str(error), file=sys.stderr)
        return 2
    except Exception:
        print("Local environment initialization failed; no values were printed.", file=sys.stderr)
        return 1
    for filename in result.created:
        print("Created " + filename)
    for filename in result.preserved:
        print("Preserved " + filename)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
