from __future__ import annotations

import base64
import io
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import boto3
import pytest
from botocore.config import Config
from botocore.response import StreamingBody
from botocore.stub import Stubber

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.storage import (
    S3Storage,
    StorageError,
    StorageLimitExceeded,
    StorageMissing,
    VersionCursor,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

NOW = datetime(2026, 11, 18, tzinfo=UTC)
KEY = f"artifacts/{uuid4()}/{uuid4()}"
BUCKET = "private-fixtures"


@pytest.fixture
def client() -> S3Client:
    return boto3.client(
        "s3",
        endpoint_url="http://localhost:9000",
        region_name="us-east-1",
        aws_access_key_id="test-key",
        aws_secret_access_key="private-test-secret",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def storage(client: S3Client) -> S3Storage:
    return S3Storage("http://localhost:9000", "us-east-1", BUCKET, "key", "secret", client=client)


@pytest.mark.parametrize("media_type", [CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE])
def test_presigned_upload_binds_size_type_checksum_and_expiry(
    client: S3Client, media_type: str
) -> None:
    body = b"region,revenue\nNorth,1.00\n"
    signed = storage(client).presign_upload(
        KEY, len(body), media_type, sha256(body).hexdigest(), 123
    )
    query = parse_qs(urlsplit(signed.url).query)
    assert query["X-Amz-Expires"] == ["123"]
    assert set(query["X-Amz-SignedHeaders"][0].split(";")) == {
        "host",
        "content-length",
        "content-type",
        "x-amz-checksum-sha256",
    }
    assert signed.headers == {
        "Content-Length": str(len(body)),
        "Content-Type": media_type,
        "x-amz-checksum-sha256": base64.b64encode(sha256(body).digest()).decode(),
    }
    assert "X-Amz-Signature" not in repr(signed)
    assert "private-test-secret" not in signed.url


@pytest.mark.parametrize(
    "key", ["other/key", "artifacts/../../private", "artifacts/a/b", "artifacts//", KEY + "/extra"]
)
def test_noncanonical_keys_are_rejected(client: S3Client, key: str) -> None:
    with pytest.raises(StorageError):
        storage(client).presign_upload(key, 1, "text/csv", sha256(b"a").hexdigest(), 60)


@pytest.mark.parametrize(
    "size,media_type,digest,ttl",
    [
        (0, "text/csv", "a" * 64, 60),
        (26_214_401, "text/csv", "a" * 64, 60),
        (True, "text/csv", "a" * 64, 60),
        (1, "text/html", "a" * 64, 60),
        (1, "text/csv", "BAD", 60),
        (1, "text/csv", "a" * 64, 0),
        (1, "text/csv", "a" * 64, 901),
    ],
)
def test_invalid_upload_contract_is_rejected(
    client: S3Client,
    size: int,
    media_type: str,
    digest: str,
    ttl: int,
) -> None:
    with pytest.raises(StorageError):
        storage(client).presign_upload(KEY, size, media_type, digest, ttl)


def test_download_is_pinned_private_attachment(client: S3Client) -> None:
    url = storage(client).presign_download(KEY, "version-1", '地域 "sales".csv', 45)
    query = parse_qs(urlsplit(url).query)
    assert query["versionId"] == ["version-1"]
    assert query["response-content-type"] == ["application/octet-stream"]
    assert query["response-cache-control"] == ["no-store"]
    assert query["response-content-disposition"][0].startswith(
        "attachment; filename=\"artifact.csv\"; filename*=UTF-8''"
    )
    assert "%22sales%22.csv" in query["response-content-disposition"][0]
    assert query["X-Amz-Expires"] == ["45"]


@pytest.mark.parametrize("version", ["", "null", "a\nversion", "x" * 1025])
def test_missing_or_invalid_versions_never_fall_back_to_current(
    client: S3Client, version: str
) -> None:
    with pytest.raises(StorageError):
        storage(client).read(KEY, version, 100)
    with pytest.raises(StorageError):
        storage(client).presign_download(KEY, version, "sales.csv", 60)


def test_head_requires_versioned_metadata(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response(
            "head_object",
            {"ContentLength": 3, "ContentType": "text/csv", "LastModified": NOW, "VersionId": "v1"},
            {"Bucket": BUCKET, "Key": KEY},
        )
        result = storage(client).head(KEY)
    assert result.version_id == "v1" and result.size_bytes == 3


def test_head_rejects_unversioned_objects(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response(
            "head_object",
            {"ContentLength": 3, "ContentType": "text/csv", "LastModified": NOW},
            {"Bucket": BUCKET, "Key": KEY},
        )
        with pytest.raises(StorageError):
            storage(client).head(KEY)


def test_missing_object_errors_are_safe(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_client_error("head_object", "NoSuchKey", "private-key and private-secret", 404)
        with pytest.raises(StorageMissing) as error:
            storage(client).head(KEY)
    assert "private-secret" not in str(error.value)
    assert KEY not in str(error.value)
    assert error.value.__suppress_context__


def test_read_uses_exact_version_and_closes_stream(client: S3Client) -> None:
    raw = io.BytesIO(b"abc")
    stream = StreamingBody(raw, 3)
    with Stubber(client) as stub:
        stub.add_response(
            "get_object",
            {"Body": stream, "ContentLength": 3, "VersionId": "v1"},
            {"Bucket": BUCKET, "Key": KEY, "VersionId": "v1"},
        )
        assert storage(client).read(KEY, "v1", 3) == b"abc"
    assert raw.closed


def test_read_rejects_oversize_before_loading_body(client: S3Client) -> None:
    raw = io.BytesIO(b"too large")
    with Stubber(client) as stub:
        stub.add_response(
            "get_object", {"Body": StreamingBody(raw, 9), "ContentLength": 9, "VersionId": "v1"}
        )
        with pytest.raises(StorageLimitExceeded):
            storage(client).read(KEY, "v1", 3)
    assert raw.closed


def test_read_rejects_backend_returning_another_version(client: S3Client) -> None:
    raw = io.BytesIO(b"abc")
    with Stubber(client) as stub:
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(raw, 3), "ContentLength": 3, "VersionId": "different"},
        )
        with pytest.raises(StorageError):
            storage(client).read(KEY, "v1", 3)
    assert raw.closed


def test_version_listing_paginates_and_includes_delete_markers(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": KEY, "VersionId": "v1", "LastModified": NOW}],
                "IsTruncated": True,
                "NextKeyMarker": KEY,
                "NextVersionIdMarker": "v1",
            },
            {
                "Bucket": BUCKET,
                "Prefix": "artifacts/",
                "MaxKeys": 3,
            },
        )
        stub.add_response(
            "list_object_versions",
            {
                "DeleteMarkers": [{"Key": KEY, "VersionId": "delete1", "LastModified": NOW}],
                "IsTruncated": False,
            },
            {
                "Bucket": BUCKET,
                "Prefix": "artifacts/",
                "MaxKeys": 2,
                "KeyMarker": KEY,
                "VersionIdMarker": "v1",
            },
        )
        versions = storage(client).list_versions(limit=3)
    assert [version.version_id for version in versions] == ["v1", "delete1"]
    assert versions[1].is_delete_marker


def test_one_page_exposes_native_resume_cursor_without_private_repr(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": KEY, "VersionId": "v1", "LastModified": NOW}],
                "IsTruncated": True,
                "NextKeyMarker": KEY,
                "NextVersionIdMarker": "v1",
            },
            {"Bucket": BUCKET, "Prefix": "artifacts/", "MaxKeys": 1},
        )
        first = storage(client).list_version_page(limit=1)
        assert first.next_cursor == VersionCursor(KEY, "v1")
        assert first.anchor == first.versions[0]
        assert KEY not in repr(first.next_cursor)
        stub.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": KEY, "VersionId": "v0", "LastModified": NOW}],
                "IsTruncated": False,
            },
            {
                "Bucket": BUCKET,
                "Prefix": "artifacts/",
                "MaxKeys": 1,
                "KeyMarker": KEY,
                "VersionIdMarker": "v1",
            },
        )
        second = storage(client).list_version_page(limit=1, cursor=first.next_cursor)
        assert second.next_cursor is None and second.versions[0].version_id == "v0"
        assert second.anchor is None


def test_truncated_page_without_resolvable_anchor_fails_closed(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response(
            "list_object_versions",
            {
                "Versions": [{"Key": KEY, "VersionId": "v1", "LastModified": NOW}],
                "IsTruncated": True,
                "NextKeyMarker": KEY,
                "NextVersionIdMarker": "not-returned",
            },
        )
        with pytest.raises(StorageError):
            storage(client).list_version_page(limit=1)


def test_cursor_must_be_within_requested_workspace_prefix(client: S3Client) -> None:
    prefix = f"artifacts/{uuid4()}/"
    with pytest.raises(StorageError):
        storage(client).list_version_page(prefix=prefix, cursor=VersionCursor(KEY, "v1"))


def test_read_deadline_is_enforced_and_body_closed(
    client: S3Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter([0.0, 6.0])
    monkeypatch.setattr("conceptflowai.artifacts.storage.monotonic", lambda: next(clock))
    raw = io.BytesIO(b"abc")
    with Stubber(client) as stub:
        stub.add_response(
            "get_object", {"Body": StreamingBody(raw, 3), "ContentLength": 3, "VersionId": "v1"}
        )
        with pytest.raises(StorageError):
            storage(client).read(KEY, "v1", 3)
    assert raw.closed


def test_delete_is_version_specific(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response(
            "delete_object", {}, {"Bucket": BUCKET, "Key": KEY, "VersionId": "old-version"}
        )
        storage(client).delete_version(KEY, "old-version")


def ready_acl() -> dict[str, object]:
    return {
        "Owner": {"ID": "owner"},
        "Grants": [
            {"Grantee": {"Type": "CanonicalUser", "ID": "owner"}, "Permission": "FULL_CONTROL"}
        ],
    }


def test_ready_requires_versioned_policyless_private_bucket(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response("head_bucket", {})
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
        stub.add_response("get_bucket_acl", ready_acl())
        stub.add_client_error("get_bucket_policy", "NoSuchBucketPolicy", "no policy", 404)
        storage(client).check_ready()


def test_private_compatibility_acl_with_empty_owner_is_supported(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response("head_bucket", {})
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
        stub.add_response(
            "get_bucket_acl",
            {
                "Owner": {"ID": ""},
                "Grants": [{"Grantee": {"Type": "CanonicalUser"}, "Permission": "FULL_CONTROL"}],
            },
        )
        stub.add_client_error("get_bucket_policy", "NoSuchBucketPolicy", "no policy", 404)
        storage(client).check_ready()


@pytest.mark.parametrize("status", ["Suspended", ""])
def test_unversioned_bucket_is_not_ready(client: S3Client, status: str) -> None:
    with Stubber(client) as stub:
        stub.add_response("head_bucket", {})
        stub.add_response("get_bucket_versioning", {"Status": status} if status else {})
        with pytest.raises(StorageError):
            storage(client).check_ready()


def test_public_acl_is_not_ready(client: S3Client) -> None:
    acl = ready_acl()
    acl["Grants"] = [
        {
            "Grantee": {"Type": "Group", "URI": "http://acs.amazonaws.com/groups/global/AllUsers"},
            "Permission": "READ",
        }
    ]
    with Stubber(client) as stub:
        stub.add_response("head_bucket", {})
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
        stub.add_response("get_bucket_acl", acl)
        with pytest.raises(StorageError):
            storage(client).check_ready()


def test_bucket_policy_is_not_ready(client: S3Client) -> None:
    with Stubber(client) as stub:
        stub.add_response("head_bucket", {})
        stub.add_response("get_bucket_versioning", {"Status": "Enabled"})
        stub.add_response("get_bucket_acl", ready_acl())
        stub.add_response(
            "get_bucket_policy", {"Policy": '{"Statement":[{"Effect":"Allow","Principal":"*"}]}'}
        )
        with pytest.raises(StorageError):
            storage(client).check_ready()
