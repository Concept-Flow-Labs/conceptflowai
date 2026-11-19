from __future__ import annotations

import base64
import hashlib
from typing import TYPE_CHECKING, Any

import pytest
from botocore.stub import Stubber

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.storage import StorageError
from tests.unit.test_artifact_storage import BUCKET, KEY, storage
from tests.unit.test_artifact_storage import client as client

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


@pytest.mark.parametrize("media_type", [CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE])
def test_source_put_binds_exact_native_checksum_size_type_and_version(
    client: S3Client, media_type: str
) -> None:
    data = b"original-source-bytes"
    expected = {
        "Bucket": BUCKET,
        "Key": KEY,
        "Body": data,
        "ContentLength": len(data),
        "ContentType": media_type,
        "ChecksumSHA256": base64.b64encode(hashlib.sha256(data).digest()).decode(),
    }
    with Stubber(client) as stub:
        stub.add_response("put_object", {"VersionId": "exact-source-v1"}, expected)
        result = storage(client).put_source(KEY, data, media_type)
        assert result.version_id == "exact-source-v1" and result.size_bytes == len(data)
        stub.add_response("put_object", {}, expected)
        with pytest.raises(StorageError):
            storage(client).put_source(KEY, data, media_type)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "data,media_type",
    [
        (b"", CSV_MEDIA_TYPE),
        (bytearray(b"x"), CSV_MEDIA_TYPE),
        (b"x", "application/pdf"),
        (b"x", "text/html"),
    ],
)
def test_source_put_cannot_write_generated_or_arbitrary_media(
    client: S3Client, data: Any, media_type: str
) -> None:
    with Stubber(client), pytest.raises(StorageError):
        storage(client).put_source(KEY, data, media_type)


@pytest.mark.parametrize("key", ["artifacts/a/b", "artifacts/../../secret", "other/key"])
def test_source_put_requires_exact_tenant_artifact_namespace(client: S3Client, key: str) -> None:
    with Stubber(client), pytest.raises(StorageError):
        storage(client).put_source(key, b"x", CSV_MEDIA_TYPE)
