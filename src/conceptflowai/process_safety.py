"""Hygiene for trusted parser/node subprocesses; this is not a code sandbox."""

import os
import time


def watch_parent(parent_pid: int) -> None:
    # Multiprocessing daemon cleanup runs only during a normal parent exit.
    # A killed worker must not leave an uncooperative trusted handler running.
    while True:
        if os.getppid() != parent_pid:
            os._exit(70)
        time.sleep(0.1)


def scrub_environment() -> None:
    """Keep reusable service secrets out of the node's inherited environment.

    Installed handlers are trusted code, not a sandbox. This removes accidental
    credential exposure; the only intended file authority is the scoped RPC API.
    """
    for name in list(os.environ):
        upper = name.upper()
        if (
            any(word in upper for word in ("SECRET", "PASSWORD", "TOKEN", "CREDENTIAL", "API_KEY"))
            or upper.endswith("_KEY")
            or upper.endswith("_PROVIDERS")
            or "DATABASE_URL" in upper
            or "REDIS_URL" in upper
            or upper.startswith("OBJECT_STORE_")
            or upper.startswith("ERASURE_JOURNAL_")
            or upper.startswith("AWS_")
            or upper
            in {
                "BOTO_CONFIG",
                "AZURE_AUTH_LOCATION",
                "GOOGLE_APPLICATION_CREDENTIALS",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "NO_PROXY",
                "NETRC",
                "PIP_INDEX_URL",
                "PIP_EXTRA_INDEX_URL",
                "UV_INDEX_URL",
                "UV_EXTRA_INDEX_URL",
                "SSH_AUTH_SOCK",
                "GIT_ASKPASS",
                "DOCKER_CONFIG",
                "KUBECONFIG",
            }
        ):
            os.environ.pop(name, None)


def silence_output() -> None:
    """Redirect process output before importing parsers; call in a child only."""
    descriptor = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(descriptor, 1)
        os.dup2(descriptor, 2)
    finally:
        os.close(descriptor)
