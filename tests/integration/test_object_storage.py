"""Actual S3-compatible private/versioned transport; no in-memory substitute."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit, urlunsplit
from uuid import uuid4
from xml.etree import ElementTree

import boto3
import httpx
import pytest
from botocore.config import Config
from dotenv import dotenv_values

from conceptflowai.artifacts.storage import (
    S3Storage,
    StorageError,
    StorageLimitExceeded,
    StorageMissing,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_s3.type_defs import CORSRuleTypeDef

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
DATA = b"region,revenue\nNorth,12.34\n"


@dataclass(frozen=True)
class ObjectFixture:
    endpoint: str
    bucket: str
    admin: S3Client
    api: S3Storage
    worker: S3Storage


def setting(name: str, fallback: str) -> str:
    return os.environ.get(name) or str(dotenv_values(ROOT / ".env").get(name) or fallback)


@pytest.fixture
def objects() -> Iterator[ObjectFixture]:
    endpoint = setting("OBJECT_STORE_ENDPOINT", "http://localhost:9000")
    if urlsplit(endpoint).hostname not in {"localhost", "127.0.0.1", "::1"}:
        pytest.fail("Object-store integration fixtures require an explicit loopback test service")
    region = setting("OBJECT_STORE_REGION", "us-east-1")
    admin = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=setting("CFA_OBJECT_STORE_TEST_ADMIN_ACCESS_KEY", "conceptflowai-root"),
        aws_secret_access_key=setting(
            "CFA_OBJECT_STORE_TEST_ADMIN_SECRET_KEY", "conceptflowai-object-root-local-secret"
        ),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"total_max_attempts": 1},
            connect_timeout=3,
            read_timeout=5,
            request_checksum_calculation="when_required",
        ),
    )
    bucket = "conceptflowai-test-" + uuid4().hex
    api = S3Storage(
        endpoint,
        region,
        bucket,
        setting("OBJECT_STORE_ACCESS_KEY", "conceptflowai-local"),
        setting("OBJECT_STORE_SECRET_KEY", "conceptflowai-object-local-secret"),
    )
    worker = S3Storage(
        endpoint,
        region,
        bucket,
        setting("CFA_OBJECT_STORE_TEST_WORKER_ACCESS_KEY", "conceptflowai-worker"),
        setting("CFA_OBJECT_STORE_TEST_WORKER_SECRET_KEY", "conceptflowai-object-worker-secret"),
    )
    created = False
    try:
        admin.create_bucket(Bucket=bucket)
        created = True
        admin.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        yield ObjectFixture(endpoint, bucket, admin, api, worker)
    finally:
        if created:
            for page in admin.get_paginator("list_object_versions").paginate(Bucket=bucket):
                for version in page.get("Versions", []):
                    admin.delete_object(
                        Bucket=bucket, Key=version["Key"], VersionId=version["VersionId"]
                    )
                for marker in page.get("DeleteMarkers", []):
                    admin.delete_object(
                        Bucket=bucket, Key=marker["Key"], VersionId=marker["VersionId"]
                    )
            admin.delete_bucket(Bucket=bucket)
        api.close()
        worker.close()
        admin.close()


def object_key(workspace: str | None = None) -> str:
    return f"artifacts/{workspace or uuid4()}/{uuid4()}"


def put(objects: ObjectFixture, key: str, data: bytes = DATA) -> str:
    signed = objects.api.presign_upload(key, len(data), "text/csv", sha256(data).hexdigest(), 60)
    response = httpx.put(
        signed.url, content=data, headers=signed.headers, trust_env=False, timeout=10
    )
    assert response.status_code == 200
    return objects.api.head(key).version_id


def test_private_versioned_bucket_and_unsigned_download_denial(objects: ObjectFixture) -> None:
    objects.api.check_ready()
    key = object_key()
    put(objects, key)
    signed = objects.api.presign_download(key, objects.api.head(key).version_id, "sales.csv", 60)
    parsed = urlsplit(signed)
    unsigned = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    assert httpx.get(unsigned, trust_env=False, timeout=10).status_code == 403


def test_native_checksum_rejects_wrong_bytes(objects: ObjectFixture) -> None:
    key = object_key()
    signed = objects.api.presign_upload(key, len(DATA), "text/csv", sha256(DATA).hexdigest(), 60)
    response = httpx.put(
        signed.url, content=b"x" * len(DATA), headers=signed.headers, trust_env=False, timeout=10
    )
    assert response.status_code == 400
    assert any(code in response.text for code in ("BadDigest", "XAmzContentChecksumMismatch"))
    with pytest.raises(StorageMissing):
        objects.api.head(key)


def test_signature_rejects_missing_checksum_and_changed_type(objects: ObjectFixture) -> None:
    key = object_key()
    signed = objects.api.presign_upload(key, len(DATA), "text/csv", sha256(DATA).hexdigest(), 60)
    missing = {
        key: value for key, value in signed.headers.items() if key != "x-amz-checksum-sha256"
    }
    assert httpx.put(
        signed.url, content=DATA, headers=missing, trust_env=False, timeout=10
    ).status_code in {400, 403}
    changed = {**signed.headers, "Content-Type": "text/html"}
    assert httpx.put(
        signed.url, content=DATA, headers=changed, trust_env=False, timeout=10
    ).status_code in {400, 403}


def test_pinned_version_survives_overwrite_and_download_is_attachment(
    objects: ObjectFixture,
) -> None:
    key = object_key()
    first = put(objects, key)
    second = put(objects, key, DATA.replace(b"North", b"South"))
    assert first != second
    assert objects.api.head(key).version_id == second
    assert objects.api.read(key, first, len(DATA)) == DATA
    signed = objects.api.presign_download(key, first, '地域 "sales".csv', 45)
    assert parse_qs(urlsplit(signed).query)["versionId"] == [first]
    response = httpx.get(signed, trust_env=False, timeout=10)
    assert response.status_code == 200 and response.content == DATA
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"].startswith("attachment;")
    assert "filename*=UTF-8''" in response.headers["content-disposition"]


def test_bounded_read_and_missing_version(objects: ObjectFixture) -> None:
    key = object_key()
    version = put(objects, key)
    with pytest.raises(StorageLimitExceeded):
        objects.api.read(key, version, len(DATA) - 1)
    with pytest.raises(StorageMissing):
        objects.api.read(key, str(uuid4()), len(DATA))


def test_listing_and_worker_only_version_deletion(objects: ObjectFixture) -> None:
    workspace = str(uuid4())
    key = object_key(workspace)
    first = put(objects, key)
    second = put(objects, key, DATA.replace(b"North", b"South"))
    objects.admin.delete_object(Bucket=objects.bucket, Key=key)
    versions = objects.worker.list_versions(f"artifacts/{workspace}/", limit=10)
    # Silo's ListBucket fallback also authorizes version enumeration.
    assert objects.api.list_versions(f"artifacts/{workspace}/", limit=10) == versions
    assert len(versions) == 3 and sum(version.is_delete_marker for version in versions) == 1
    with pytest.raises(StorageError):
        objects.api.delete_version(key, first)
    objects.worker.delete_version(key, first)
    objects.worker.delete_version(key, first)
    with pytest.raises(StorageMissing):
        objects.api.read(key, first, len(DATA))
    assert objects.api.read(key, second, len(DATA)) != DATA


def test_native_version_cursor_resumes_past_retained_objects(objects: ObjectFixture) -> None:
    workspace = str(uuid4())
    key = object_key(workspace)
    expected = {put(objects, key) for _ in range(3)}
    first = objects.worker.list_version_page(f"artifacts/{workspace}/", limit=1)
    assert len(first.versions) == 1 and first.next_cursor is not None
    assert first.anchor == first.versions[0]
    second = objects.worker.list_version_page(
        f"artifacts/{workspace}/", limit=1, cursor=first.next_cursor
    )
    assert len(second.versions) == 1 and second.next_cursor is not None
    objects.worker.delete_version(first.anchor.key, first.anchor.version_id)
    third = objects.worker.list_version_page(
        f"artifacts/{workspace}/", limit=1, cursor=second.next_cursor
    )
    assert len(third.versions) == 1 and third.next_cursor is None
    assert second.anchor is not None
    objects.worker.delete_version(second.anchor.key, second.anchor.version_id)
    assert {
        first.versions[0].version_id,
        second.versions[0].version_id,
        third.versions[0].version_id,
    } == expected


def test_suspended_versioning_and_bucket_policy_fail_readiness(objects: ObjectFixture) -> None:
    objects.admin.put_bucket_versioning(
        Bucket=objects.bucket, VersioningConfiguration={"Status": "Suspended"}
    )
    with pytest.raises(StorageError):
        objects.api.check_ready()
    objects.admin.put_bucket_versioning(
        Bucket=objects.bucket, VersioningConfiguration={"Status": "Enabled"}
    )
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": "*",
                "Action": ["s3:GetObject"],
                "Resource": [f"arn:aws:s3:::{objects.bucket}/*"],
            }
        ],
    }
    objects.admin.put_bucket_policy(Bucket=objects.bucket, Policy=json.dumps(policy))
    try:
        with pytest.raises(StorageError):
            objects.api.check_ready()
    finally:
        objects.admin.delete_bucket_policy(Bucket=objects.bucket)


def test_browser_preflight_uses_only_configured_origins_methods_and_headers(
    objects: ObjectFixture,
) -> None:
    namespace = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    document = ElementTree.parse(ROOT / "infra/compose/object-store/cors.xml").getroot()
    rules = document.findall("s3:CORSRule", namespace)
    assert len(rules) == 1
    rule = rules[0]

    def values(name: str) -> list[str]:
        return [element.text or "" for element in rule.findall(f"s3:{name}", namespace)]

    configuration: CORSRuleTypeDef = {
        "AllowedOrigins": values("AllowedOrigin"),
        "AllowedMethods": values("AllowedMethod"),
        "AllowedHeaders": values("AllowedHeader"),
        "ExposeHeaders": values("ExposeHeader"),
        "MaxAgeSeconds": int(rule.findtext("s3:MaxAgeSeconds", namespaces=namespace) or "0"),
    }
    objects.admin.put_bucket_cors(
        Bucket=objects.bucket, CORSConfiguration={"CORSRules": [configuration]}
    )
    signed = objects.api.presign_upload(
        object_key(), len(DATA), "text/csv", sha256(DATA).hexdigest(), 60
    )
    requested = "content-type,content-length,x-amz-checksum-sha256"
    with httpx.Client(trust_env=False, timeout=5) as browser:
        for origin in ("http://localhost:8000", "https://localhost:8000"):
            for method in ("PUT", "GET", "HEAD"):
                response = browser.options(
                    signed.url,
                    headers={
                        "Origin": origin,
                        "Access-Control-Request-Method": method,
                        "Access-Control-Request-Headers": requested,
                    },
                )
                assert response.status_code == 200
                assert response.headers["Access-Control-Allow-Origin"] == origin
                assert set(response.headers["Access-Control-Allow-Methods"].split(", ")) == {
                    "PUT",
                    "GET",
                    "HEAD",
                }
                assert set(requested.split(",")) <= {
                    value.strip().lower()
                    for value in response.headers["Access-Control-Allow-Headers"].split(",")
                }
        for origin, method, headers in (
            ("https://untrusted.example", "PUT", requested),
            ("http://localhost:8000", "DELETE", requested),
            ("http://localhost:8000", "PUT", "x-untrusted-header"),
        ):
            response = browser.options(
                signed.url,
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": method,
                    "Access-Control-Request-Headers": headers,
                },
            )
            assert response.status_code == 403
            assert "Access-Control-Allow-Origin" not in response.headers
