"""Construct the storage adapter only after explicit deployment validation."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from conceptflowai.standalone.storage import LocalStorage

import base64

from conceptflowai.artifacts.storage import S3Storage
from conceptflowai.config import ArtifactConfiguration


def storage_from_settings(settings: ArtifactConfiguration) -> S3Storage | LocalStorage:
    settings.require_object_store()
    if settings.local_storage_directory is not None:
        from conceptflowai.standalone.storage import LocalStorage

        assert settings.local_storage_signing_key is not None
        return LocalStorage(
            settings.local_storage_directory,
            settings.local_storage_public_origin,
            base64.b64decode(settings.local_storage_signing_key.get_secret_value(), validate=True),
            timeout_seconds=settings.object_store_timeout_seconds,
        )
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
