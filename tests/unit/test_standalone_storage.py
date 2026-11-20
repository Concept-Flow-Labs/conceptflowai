"""Owned filesystem/capability tests; no project files or external services."""

import base64
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.storage import (
    MAX_UPLOAD_BYTES,
    StorageError,
    StorageLimitExceeded,
    StorageMissing,
    VersionCursor,
)
from conceptflowai.standalone.storage import (
    LocalStorage,
    StorageCapabilityError,
    StorageUploadRejected,
)
from conceptflowai.standalone.storage_routes import local_storage_router

BODY = b"region,revenue\nNorth,0.10\n"
SIGNING = b"k" * 32
ORIGIN = "http://localhost:8000"


def key() -> str:
    return f"artifacts/{uuid4()}/{uuid4()}"


def token(url: str) -> str:
    return parse_qs(urlsplit(url).query)["token"][0]


def store(tmp_path: Path, **options: Any) -> LocalStorage:
    return LocalStorage(tmp_path.resolve() / "objects", ORIGIN, SIGNING, **options)


def transfer(storage: LocalStorage, object_key: str, body: bytes = BODY) -> Any:
    signed = storage.presign_upload(
        object_key, len(body), CSV_MEDIA_TYPE, hashlib.sha256(body).hexdigest(), 60
    )
    writer = storage.begin_upload(token(signed.url), signed.headers)
    try:
        for position in range(0, len(body), 4):
            writer.write(body[position : position + 4])
        return writer.finish()
    finally:
        writer.close()


def test_versioned_source_and_generated_objects_remain_immutable(tmp_path: Path) -> None:
    storage = store(tmp_path)
    object_key = key()
    first = transfer(storage, object_key)
    later = storage.put_source(object_key, b"a,b\n1,2\n", CSV_MEDIA_TYPE)
    pdf = storage.put_generated(key(), b"%PDF-1.7\nfixture", "application/pdf")
    table = storage.put_generated(key(), b'{"rows":[]}', "application/vnd.conceptflowai.table+json")
    assert first.version_id != later.version_id
    assert storage.head(object_key) == later
    assert storage.read(object_key, first.version_id, len(BODY)) == BODY
    assert storage.read(pdf.key, pdf.version_id, 100).startswith(b"%PDF")
    assert storage.read(table.key, table.version_id, 100) == b'{"rows":[]}'
    assert first.last_modified.tzinfo is not None
    for path in storage.directory.rglob("*"):
        assert path.stat().st_mode & 0o077 == 0
    storage.close()
    with pytest.raises(StorageError):
        storage.check_ready()


@pytest.mark.parametrize("part", ["payload", "signature"])
def test_capabilities_reject_noncanonical_unused_base64_bits(tmp_path: Path, part: str) -> None:
    storage = store(tmp_path)
    stored = storage.put_source(key(), BODY, CSV_MEDIA_TYPE)
    for length in range(1, 4):
        supplied = token(
            storage.presign_download(stored.key, stored.version_id, "a" * length + ".csv", 60)
        )
        payload, signature = supplied.split(".")
        selected = payload if part == "payload" else signature
        if len(selected) % 4 in {2, 3}:
            break
    else:
        raise AssertionError("Fixture must include unused base64 padding bits")
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    alias = selected[:-1] + alphabet[alphabet.index(selected[-1]) + 1]
    padding = "=" * (-len(selected) % 4)
    assert alias != selected
    assert base64.urlsafe_b64decode(alias + padding) == base64.urlsafe_b64decode(selected + padding)
    assert storage.download(supplied)[0] == BODY
    modified = alias + "." + signature if part == "payload" else payload + "." + alias
    with pytest.raises(StorageCapabilityError):
        storage.download(modified)


@pytest.mark.parametrize("media_type", [CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE])
def test_upload_url_binds_private_key_type_size_hash_version_and_method(
    tmp_path: Path, media_type: str
) -> None:
    storage = store(tmp_path)
    signed = storage.presign_upload(key(), 3, media_type, hashlib.sha256(b"abc").hexdigest(), 45)
    assert signed.url.startswith(ORIGIN + "/api/v1/local-storage/object?token=")
    assert signed.headers == {
        "Content-Length": "3",
        "Content-Type": media_type,
        "x-amz-checksum-sha256": base64.b64encode(hashlib.sha256(b"abc").digest()).decode(),
    }
    assert token(signed.url) not in repr(signed) and SIGNING.decode() not in signed.url
    with pytest.raises(StorageCapabilityError):
        storage.download(token(signed.url))
    supplied = token(signed.url)
    bad = supplied[:-1] + ("a" if supplied[-1] != "a" else "b")
    with pytest.raises(StorageCapabilityError):
        storage.begin_upload(bad, signed.headers)


@pytest.mark.parametrize(
    "object_key",
    [
        "other/key",
        "artifacts/../../secrets",
        "artifacts/a/b",
        "artifacts//",
        "artifacts/" + str(uuid4()).upper() + "/" + str(uuid4()),
        key() + "/extra",
    ],
)
def test_noncanonical_keys_are_rejected_before_file_creation(
    tmp_path: Path, object_key: str
) -> None:
    storage = store(tmp_path)
    with pytest.raises(StorageError):
        storage.presign_upload(object_key, 1, CSV_MEDIA_TYPE, "a" * 64, 60)
    assert not (storage.directory / "objects").exists()


@pytest.mark.parametrize(
    "size,media,digest,ttl",
    [
        (0, CSV_MEDIA_TYPE, "a" * 64, 60),
        (True, CSV_MEDIA_TYPE, "a" * 64, 60),
        (MAX_UPLOAD_BYTES + 1, CSV_MEDIA_TYPE, "a" * 64, 60),
        (1, "text/html", "a" * 64, 60),
        (1, CSV_MEDIA_TYPE, "BAD", 60),
        (1, CSV_MEDIA_TYPE, "a" * 64, 0),
        (1, CSV_MEDIA_TYPE, "a" * 64, 901),
    ],
)
def test_upload_contract_limits_are_fail_closed(
    tmp_path: Path, size: int, media: str, digest: str, ttl: int
) -> None:
    with pytest.raises(StorageError):
        store(tmp_path).presign_upload(key(), size, media, digest, ttl)


@pytest.mark.parametrize(
    "changes",
    [{"Content-Type": "text/html"}, {"Content-Length": "100"}, {"x-amz-checksum-sha256": "bad"}],
)
def test_upload_header_changes_are_rejected(tmp_path: Path, changes: dict[str, str]) -> None:
    storage = store(tmp_path)
    signed = storage.presign_upload(
        key(), len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 60
    )
    with pytest.raises(StorageUploadRejected):
        storage.begin_upload(token(signed.url), signed.headers | changes)


@pytest.mark.parametrize("body", [BODY[:-1], BODY + b"x", b"x" * len(BODY)])
def test_partial_oversized_and_corrupt_uploads_never_publish(tmp_path: Path, body: bytes) -> None:
    storage = store(tmp_path)
    object_key = key()
    signed = storage.presign_upload(
        object_key, len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 60
    )
    writer = storage.begin_upload(token(signed.url), signed.headers)
    try:
        with pytest.raises(StorageUploadRejected):
            writer.write(body)
            writer.finish()
    finally:
        writer.close()
    assert storage.list_versions() == []
    assert not list(storage.directory.rglob(".pending-*"))
    with pytest.raises(StorageMissing):
        storage.head(object_key)


def test_expired_or_wrong_installation_capabilities_do_not_publish(tmp_path: Path) -> None:
    now = [1000.0]
    storage = store(tmp_path, clock=lambda: now[0])
    signed = storage.presign_upload(
        key(), len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 1
    )
    other = LocalStorage(tmp_path.resolve() / "other", ORIGIN, b"x" * 32)
    with pytest.raises(StorageCapabilityError):
        other.begin_upload(token(signed.url), signed.headers)
    writer = storage.begin_upload(token(signed.url), signed.headers)
    try:
        writer.write(BODY)
        now[0] = 1001.0
        with pytest.raises(StorageCapabilityError):
            writer.finish()
    finally:
        writer.close()
    assert storage.list_versions() == []


def test_replaying_upload_does_not_overwrite_an_existing_version(tmp_path: Path) -> None:
    storage = store(tmp_path)
    object_key = key()
    signed = storage.presign_upload(
        object_key, len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 60
    )
    first = storage.begin_upload(token(signed.url), signed.headers)
    later = storage.begin_upload(token(signed.url), signed.headers)
    try:
        first.write(BODY)
        stored = first.finish()
        later.write(BODY)
        with pytest.raises(StorageCapabilityError):
            later.finish()
        assert storage.read(object_key, stored.version_id, 100) == BODY
        assert len(storage.list_versions()) == 1
    finally:
        first.close()
        later.close()


def test_counter_and_head_survive_restart_and_concurrent_writes(tmp_path: Path) -> None:
    storage = store(tmp_path)
    object_key = key()
    first = storage.put_source(object_key, BODY, CSV_MEDIA_TYPE)
    storage.close()
    storage = store(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(
            executor.map(
                lambda i: storage.put_source(object_key, f"a,b\n{i},2\n".encode(), CSV_MEDIA_TYPE),
                range(8),
            )
        )
    assert len({r.version_id for r in results}) == 8
    assert len(storage.list_versions()) == 9
    assert storage.head(object_key).version_id in {r.version_id for r in results}
    assert storage.read(object_key, first.version_id, 100) == BODY


def test_download_is_pinned_and_never_uses_latest_version(tmp_path: Path) -> None:
    now = [1000.0]
    storage = store(tmp_path, clock=lambda: now[0])
    object_key = key()
    first = storage.put_source(object_key, BODY, CSV_MEDIA_TYPE)
    url = storage.presign_download(object_key, first.version_id, '地域 "sales".csv', 10)
    storage.put_source(object_key, b"a,b\n1,2\n", CSV_MEDIA_TYPE)
    body, disposition = storage.download(token(url))
    assert (
        body == BODY and disposition.startswith("attachment;") and "%22sales%22.csv" in disposition
    )
    now[0] = 1010.0
    with pytest.raises(StorageCapabilityError):
        storage.download(token(url))


@pytest.mark.parametrize("version", ["", "null", "../x", "v1", str(uuid4()).upper()])
def test_bad_versions_do_not_fall_back(tmp_path: Path, version: str) -> None:
    storage = store(tmp_path)
    with pytest.raises(StorageError):
        storage.read(key(), version, 100)
    with pytest.raises(StorageError):
        storage.presign_download(key(), version, "file.csv", 60)


def test_read_bounds_and_corruption_are_detected(tmp_path: Path) -> None:
    storage = store(tmp_path)
    item = storage.put_source(key(), BODY, CSV_MEDIA_TYPE)
    with pytest.raises(StorageLimitExceeded):
        storage.read(item.key, item.version_id, 1)
    path = storage.directory / "objects" / Path(*item.key.split("/")[1:]) / item.version_id / "data"
    path.write_bytes(b"x" * len(BODY))
    with pytest.raises(StorageError):
        storage.read(item.key, item.version_id, 100)


def test_private_root_rejects_existing_files_permissions_and_symlinks(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o700)
    (foreign / "user-file").write_text("preserve")
    with pytest.raises(StorageError):
        LocalStorage(foreign.resolve(), ORIGIN, SIGNING)
    assert sorted(p.name for p in foreign.iterdir()) == ["user-file"]
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    with pytest.raises(StorageError):
        LocalStorage(public.resolve(), ORIGIN, SIGNING)
    link = tmp_path / "link"
    link.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(StorageError):
        LocalStorage(link.absolute(), ORIGIN, SIGNING)


@pytest.mark.parametrize("target", ["workspace", "artifact", "version", "data", "metadata"])
def test_nested_symlinks_are_never_followed(tmp_path: Path, target: str) -> None:
    storage = store(tmp_path)
    item = storage.put_source(key(), BODY, CSV_MEDIA_TYPE)
    parts = ["objects", *item.key.split("/")[1:], item.version_id]
    candidate = storage.directory / Path(
        *parts[: {"workspace": 2, "artifact": 3, "version": 4}.get(target, 4)]
    )
    if target in {"data", "metadata"}:
        candidate /= "data" if target == "data" else "metadata.json"
    preserved = tmp_path / "preserved"
    candidate.rename(preserved)
    candidate.symlink_to(preserved, target_is_directory=preserved.is_dir())
    with pytest.raises(StorageError):
        storage.read(item.key, item.version_id, 100)
    if preserved.is_file():
        assert preserved.stat().st_size > 0


def test_hardlink_and_public_metadata_rejected_without_deleting_foreign_file(
    tmp_path: Path,
) -> None:
    storage = store(tmp_path)
    item = storage.put_source(key(), BODY, CSV_MEDIA_TYPE)
    data = storage.directory / "objects" / Path(*item.key.split("/")[1:]) / item.version_id / "data"
    external = tmp_path / "external"
    os.link(data, external)
    with pytest.raises(StorageError):
        storage.read(item.key, item.version_id, 100)
    with pytest.raises(StorageError):
        storage.delete_version(item.key, item.version_id)
    assert external.read_bytes() == BODY
    external.unlink()
    data.chmod(0o644)
    with pytest.raises(StorageError):
        storage.read(item.key, item.version_id, 100)


def test_listing_prefix_pages_cursors_and_idempotent_exact_deletion(tmp_path: Path) -> None:
    storage = store(tmp_path)
    one = key()
    other = key()
    versions = [storage.put_source(one, BODY, CSV_MEDIA_TYPE) for _ in range(3)]
    preserved = storage.put_source(other, BODY, CSV_MEDIA_TYPE)
    prefix = "/".join(one.split("/")[:2]) + "/"
    first = storage.list_version_page(prefix, limit=2)
    assert len(first.versions) == 2 and first.next_cursor and first.anchor in first.versions
    second = storage.list_version_page(prefix, limit=2, cursor=first.next_cursor)
    assert len(second.versions) == 1 and second.next_cursor is None
    assert {v.version_id for v in first.versions + second.versions} == {
        v.version_id for v in versions
    }
    with pytest.raises(StorageError):
        storage.list_version_page(prefix, cursor=VersionCursor(one, str(uuid4())))
    for item in versions:
        storage.delete_version(item.key, item.version_id)
        storage.delete_version(item.key, item.version_id)
    with pytest.raises(StorageMissing):
        storage.head(one)
    assert storage.read(preserved.key, preserved.version_id, 100) == BODY
    assert len(storage.list_versions()) == 1


def test_interrupted_delete_is_recoverable_and_pending_cleanup_preserves_active(
    tmp_path: Path,
) -> None:
    now = [1000.0]
    storage = store(tmp_path, clock=lambda: now[0])
    item = storage.put_source(key(), BODY, CSV_MEDIA_TYPE)
    directory = storage.directory / "objects" / Path(*item.key.split("/")[1:]) / item.version_id
    (directory / "data").unlink()
    storage.delete_version(item.key, item.version_id)
    assert storage.list_versions() == []
    signed = storage.presign_upload(
        key(), len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 10
    )
    writer = storage.begin_upload(token(signed.url), signed.headers)
    try:
        writer.write(BODY)
        assert storage.cleanup_pending() == 0
        now[0] = 1010.0
        assert storage.cleanup_pending() == 1
        with pytest.raises(StorageCapabilityError):
            writer.finish()
    finally:
        writer.close()
    assert not list(storage.directory.rglob(".pending-*"))


def test_transfer_routes_stream_and_enforce_capability_without_cookie(tmp_path: Path) -> None:
    storage = store(tmp_path)
    object_key = key()
    signed = storage.presign_upload(
        object_key, len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 60
    )
    app = FastAPI()
    app.include_router(local_storage_router(storage))
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.put(signed.url, content=BODY, headers=signed.headers)
        assert response.status_code == 204 and response.headers["x-amz-version-id"]
        stored = storage.head(object_key)
        url = storage.presign_download(object_key, stored.version_id, "file.csv", 60)
        response = client.get(url)
        assert response.status_code == 200 and response.content == BODY
        assert response.headers["content-type"] == "application/octet-stream"
        assert (
            response.headers["cache-control"] == "no-store"
            and response.headers["referrer-policy"] == "no-referrer"
        )
        assert (
            response.headers["x-content-type-options"] == "nosniff"
            and "sandbox" in response.headers["content-security-policy"]
        )
        assert response.headers["content-disposition"].startswith("attachment;")
        assert client.get(signed.url).status_code == 403
        assert client.put(signed.url, content=BODY, headers=signed.headers).status_code == 403


@pytest.mark.parametrize(
    "suffix", ["", "?token=private-bad-token", "?token=a&token=b", "?token=x&other=private"]
)
def test_invalid_route_queries_are_safe_and_never_echo_values(tmp_path: Path, suffix: str) -> None:
    app = FastAPI()
    app.include_router(local_storage_router(store(tmp_path)))
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/api/v1/local-storage/object" + suffix)
    assert response.status_code == 403 and "private" not in response.text.lower().replace(
        "private file", ""
    )
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com",
        "http://user:secret@localhost",
        "http://localhost/path",
        "http://localhost?token=x",
    ],
)
def test_only_exact_loopback_origins_are_accepted(tmp_path: Path, origin: str) -> None:
    with pytest.raises(StorageError):
        LocalStorage(tmp_path.resolve() / "objects", origin, SIGNING)


def test_corrupt_counter_format_marker_or_wrong_key_fails_closed(tmp_path: Path) -> None:
    storage = store(tmp_path)
    (storage.directory / ".sequence").unlink()
    with pytest.raises(StorageError):
        storage.put_source(key(), BODY, CSV_MEDIA_TYPE)
    with pytest.raises(StorageError):
        store(tmp_path)
    (storage.directory / ".sequence").write_bytes(b"0\n")
    (storage.directory / ".sequence").chmod(0o600)
    (storage.directory / ".format").write_bytes(b"other")
    with pytest.raises(StorageError):
        store(tmp_path)
    with pytest.raises(StorageError):
        LocalStorage(tmp_path.resolve() / "new", ORIGIN, b"bad")


def test_real_loopback_http_upload_download_and_shutdown(tmp_path: Path) -> None:
    import socket
    import threading
    import time

    import httpx
    import uvicorn

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    storage = LocalStorage(tmp_path.resolve() / "http-objects", origin, SIGNING)
    app = FastAPI()
    app.include_router(local_storage_router(storage))
    server = uvicorn.Server(
        uvicorn.Config(app, access_log=False, log_config=None, log_level="critical", lifespan="off")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        object_key = key()
        signed = storage.presign_upload(
            object_key, len(BODY), CSV_MEDIA_TYPE, hashlib.sha256(BODY).hexdigest(), 60
        )
        with httpx.Client(timeout=5, trust_env=False) as client:
            upload = client.put(signed.url, content=BODY, headers=signed.headers)
            assert upload.status_code == 204
            version = upload.headers["x-amz-version-id"]
            url = storage.presign_download(object_key, version, "download.csv", 60)
            download = client.get(url)
            assert download.status_code == 200 and download.content == BODY
            assert download.headers["cache-control"] == "no-store"
            assert client.get(signed.url).status_code == 403
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        storage.close()
    assert not thread.is_alive()
