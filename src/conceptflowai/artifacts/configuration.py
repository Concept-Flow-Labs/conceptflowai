"""Construct the storage adapter only after explicit deployment validation."""

from conceptflowai.artifacts.storage import S3Storage
from conceptflowai.config import ArtifactConfiguration


def storage_from_settings(settings: ArtifactConfiguration) -> S3Storage:
    settings.require_object_store()
    assert settings.object_store_endpoint and settings.object_store_bucket
    assert settings.object_store_access_key and settings.object_store_secret_key
    return S3Storage(
        endpoint_url=settings.object_store_endpoint,
        region=settings.object_store_region,
        bucket=settings.object_store_bucket,
        access_key=settings.object_store_access_key.get_secret_value(),
        secret_key=settings.object_store_secret_key.get_secret_value(),
        timeout_seconds=settings.object_store_timeout_seconds,
    )
