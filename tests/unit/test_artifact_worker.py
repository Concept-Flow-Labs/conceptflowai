import base64
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import SecretStr

from conceptflowai.artifacts.storage import ObjectVersion, VersionCursor
from conceptflowai.artifacts.worker import CleanupCursor
from conceptflowai.config import ArtifactWorkerSettings


@pytest.mark.parametrize("marker", ["x", "😀"])
def test_cleanup_cursor_roundtrips_maximum_native_marker_lengths(marker: str) -> None:
    key = f"artifacts/{uuid4()}/{uuid4()}"
    cursor = CleanupCursor(
        VersionCursor(key + marker * (4096 - len(key)), marker * 1024),
        ObjectVersion(key, marker * 1024, datetime.now(UTC)),
    )
    encoded = cursor.encode()
    assert len(encoded) <= 131_072
    assert CleanupCursor.decode(encoded) == cursor


@pytest.mark.parametrize(
    "value", ["invalid!", "a" * 131_073, base64.urlsafe_b64encode(b"[[[[[").decode()]
)
def test_malformed_cursors_are_safe_errors(value: str) -> None:
    with pytest.raises(ValueError, match="Invalid artifact cleanup cursor"):
        CleanupCursor.decode(value)


def test_worker_storage_aliases_are_separate_from_api_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OBJECT_STORE_ACCESS_KEY", "api-key")
    monkeypatch.setenv("OBJECT_STORE_SECRET_KEY", "api-secret")
    monkeypatch.setenv("OBJECT_STORE_WORKER_ACCESS_KEY", "worker-key")
    monkeypatch.setenv("OBJECT_STORE_WORKER_SECRET_KEY", "worker-secret")
    settings = ArtifactWorkerSettings(
        _env_file=None,
        artifact_database_url=SecretStr("postgresql://worker:private-password@localhost/db"),
        object_store_endpoint="http://localhost:9000",
        object_store_bucket="test-bucket",
    )
    assert settings.object_store_access_key is not None
    assert settings.object_store_access_key.get_secret_value() == "worker-key"
    assert "private-password" not in repr(settings) and "worker-secret" not in repr(settings)
