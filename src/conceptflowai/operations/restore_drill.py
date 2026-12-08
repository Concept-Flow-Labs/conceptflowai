"""Synthetic, same-image, offline native Silo volume recovery proof.

``python -m conceptflowai.operations.restore_drill`` creates only fresh labelled
Docker resources, uses the already-present pinned development image, and removes
only those resources. It never reads a project volume, database or credential.
The evidence is written exclusively under /private/tmp. This is not a database
restore, encrypted-backup recovery, multi-drive recovery or an RPO/RTO claim.

The native profile follows the complete, offline-volume procedure documented at
https://silo.pgsty.com/compatibility/migration/ and the volume archive procedure at
https://docs.docker.com/engine/storage/volumes/ . Copying a running Silo directory
is unsafe even after clients stop, because background storage workers mutate it.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from urllib.parse import urlsplit
from uuid import uuid4

import boto3
from botocore.awsrequest import AWSPreparedRequest, AWSResponse
from botocore.compat import HTTPHeaders
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

SILO_IMAGE = "pgsty/silo:RELEASE.2026-11-12T00-00-00Z"
ARCHIVE_TOOL_IMAGE = "postgres:17.12-bookworm"
PROFILE = "silo-single-drive-offline-native-v1"
_LABEL = "io.conceptflowai.native-restore-drill"
_ROLE_LABEL = _LABEL + ".role"
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_RESOURCE_ID = re.compile(r"^[0-9a-f]{64}$")
_MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
_MAX_DOCKER_OUTPUT = 1024 * 1024
_DOCKER_COMMAND_TIMEOUT = 35.0
_CAPTURE = """
test -f /source/.minio.sys/format.json
tar --format=posix --xattrs --xattrs-include='*' --acls --selinux --numeric-owner \
    --one-file-system -cpf /archive/native.tar -C /source .
sync
tar --xattrs --xattrs-include='*' --acls --selinux --numeric-owner \
    --compare -f /archive/native.tar -C /source
sha256sum /archive/native.tar
stat -c %s /archive/native.tar
"""
_RESTORE = """
test "$(ls -A /restore)" = ""
tar --xattrs --xattrs-include='*' --acls --selinux --numeric-owner \
    --same-owner --same-permissions -xpf /archive/native.tar -C /restore
sync
test -f /restore/.minio.sys/format.json
tar --xattrs --xattrs-include='*' --acls --selinux --numeric-owner \
    --compare -f /archive/native.tar -C /restore
"""


class NativeRestoreError(RuntimeError):
    """Safe error: Docker output, credentials and provider bodies are discarded."""

    def __init__(self, code: str, drill_id: str = "", *, cleanup_complete: bool = False) -> None:
        self.code = code
        self.drill_id = drill_id
        self.cleanup_complete = cleanup_complete
        super().__init__(code)


@dataclass(frozen=True)
class NativeVersionEvidence:
    key: str
    version_id: str
    sha256: str
    size_bytes: int
    content_type: str
    metadata: dict[str, str]
    tags: tuple[tuple[str, str], ...]
    etag: str
    last_modified: str
    is_latest: bool


@dataclass(frozen=True)
class NativeMarkerEvidence:
    key: str
    version_id: str
    last_modified: str
    is_latest: bool


@dataclass(frozen=True)
class NativeRestoreEvidence:
    format_version: Literal["conceptflowai-native-restore-evidence-v1"]
    drill_id: str
    profile: str
    started_at: str
    completed_at: str
    duration_seconds: float
    image_ref: str
    image_id: str
    image_repo_digests: tuple[str, ...]
    image_architecture: str
    archive_tool_image_ref: str
    archive_tool_image_id: str
    archive_tool_repo_digests: tuple[str, ...]
    archive_size_bytes: int
    archive_sha256: str
    versions: tuple[NativeVersionEvidence, ...]
    delete_markers: tuple[NativeMarkerEvidence, ...]
    checks: tuple[str, ...]
    remaining_gates: tuple[str, ...]
    resources_removed: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _Resource:
    kind: Literal["container", "volume", "network"]
    name: str
    role: str
    identifier: str = ""


@dataclass
class _DockerFixture:
    drill_id: str
    deadline: float
    resources: list[_Resource] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict, repr=False)
    cleanup_deadline: float | None = None
    last_operation: str = ""

    def __post_init__(self) -> None:
        self.environment = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CONTEXT"}
        }

    def command(
        self,
        arguments: list[str],
        *,
        environment: dict[str, str] | None = None,
        cleanup: bool = False,
        timeout: float = _DOCKER_COMMAND_TIMEOUT,
    ) -> str | None:
        output = self.raw_command(
            arguments, environment=environment, cleanup=cleanup, timeout=timeout
        )
        try:
            return output.decode("utf-8").strip()
        except UnicodeError:
            raise NativeRestoreError("NATIVE_DOCKER_RESPONSE_INVALID") from None

    def raw_command(
        self,
        arguments: list[str],
        *,
        environment: dict[str, str] | None = None,
        cleanup: bool = False,
        input_data: bytes | None = None,
        timeout: float = _DOCKER_COMMAND_TIMEOUT,
    ) -> bytes:
        self.last_operation = " ".join(arguments[:2])
        deadline = self.cleanup_deadline if cleanup else self.deadline
        remaining = min(
            20.0 if cleanup else timeout, (deadline or self.deadline) - time.monotonic()
        )
        if remaining <= 0:
            raise NativeRestoreError("NATIVE_DRILL_TIMEOUT")
        try:
            result = subprocess.run(
                ["docker", *arguments],
                input=input_data if input_data is not None else b"",
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=remaining,
                check=False,
                env=self.environment if environment is None else self.environment | environment,
            )
        except subprocess.TimeoutExpired:
            raise NativeRestoreError("NATIVE_DOCKER_COMMAND_TIMEOUT") from None
        except (OSError, subprocess.SubprocessError):
            raise NativeRestoreError("NATIVE_DOCKER_UNAVAILABLE") from None
        if result.returncode:
            raise NativeRestoreError("NATIVE_DOCKER_COMMAND_FAILED")
        if len(result.stdout) > _MAX_DOCKER_OUTPUT:
            raise NativeRestoreError("NATIVE_DOCKER_OUTPUT_LIMIT")
        return result.stdout

    def inspect(self, resource: _Resource, template: str, *, cleanup: bool = False) -> str | None:
        arguments = [resource.kind, "ls"]
        if resource.kind == "container":
            arguments.append("--all")
        name_field = ".Names" if resource.kind == "container" else ".Name"
        names = self.command(
            [*arguments, "--filter", f"name={resource.name}", "--format", "{{" + name_field + "}}"],
            cleanup=cleanup,
        )
        if names is None or resource.name not in names.splitlines():
            return None
        return self.command(
            [resource.kind, "inspect", "--format", template, resource.identifier or resource.name],
            cleanup=cleanup,
        )

    def owned(self, resource: _Resource, *, cleanup: bool = False) -> bool:
        label_field = ".Config.Labels" if resource.kind == "container" else ".Labels"
        raw = self.inspect(resource, "{{json " + label_field + "}}", cleanup=cleanup)
        try:
            labels = json.loads(raw) if raw else None
        except (ValueError, TypeError):
            return False
        if not isinstance(labels, dict) or labels.get(_LABEL) != self.drill_id:
            return False
        if labels.get(_ROLE_LABEL) != resource.role:
            return False
        name = self.inspect(resource, "{{.Name}}", cleanup=cleanup)
        return name is not None and name.removeprefix("/") == resource.name

    def create(self, kind: Literal["volume", "network"], role: str) -> _Resource:
        name = f"cfa-restore-{self.drill_id}-{role}"
        resource = _Resource(kind, name, role)
        if self.inspect(resource, "{{.Name}}") is not None:
            raise NativeRestoreError("NATIVE_RESOURCE_ALREADY_EXISTS")
        # Keep an attempted creation in the ledger if the command response is lost.
        self.resources.append(resource)
        arguments = [
            kind,
            "create",
            "--label",
            f"{_LABEL}={self.drill_id}",
            "--label",
            f"{_ROLE_LABEL}={role}",
        ]
        arguments += ["--internal"] if kind == "network" else ["--driver", "local"]
        identifier = self.command([*arguments, name])
        if not self.owned(resource):
            raise NativeRestoreError("NATIVE_RESOURCE_OWNERSHIP_FAILED")
        if kind == "network" and (identifier is None or not _RESOURCE_ID.fullmatch(identifier)):
            raise NativeRestoreError("NATIVE_DOCKER_RESPONSE_INVALID")
        return resource

    def container(
        self,
        role: str,
        image: str,
        arguments: list[str],
        command: list[str],
        *,
        environment: dict[str, str] | None = None,
    ) -> _Resource:
        name = f"cfa-restore-{self.drill_id}-{role}"
        resource = _Resource("container", name, role)
        if self.inspect(resource, "{{.Name}}") is not None:
            raise NativeRestoreError("NATIVE_RESOURCE_ALREADY_EXISTS")
        self.resources.append(resource)
        identifier = self.command(
            [
                "container",
                "create",
                "--pull=never",
                "--name",
                name,
                "--label",
                f"{_LABEL}={self.drill_id}",
                "--label",
                f"{_ROLE_LABEL}={role}",
                "--restart=no",
                "--log-driver=none",
                "--security-opt=no-new-privileges:true",
                "--cap-drop=ALL",
                "--pids-limit=128",
                "--memory=512m",
                "--memory-swap=512m",
                "--cpus=1",
                *arguments,
                image,
                *command,
            ],
            environment=environment,
        )
        if identifier is None or not _RESOURCE_ID.fullmatch(identifier):
            raise NativeRestoreError("NATIVE_DOCKER_RESPONSE_INVALID")
        created = _Resource("container", name, role, identifier)
        self.resources[-1] = created
        if not self.owned(created) or self.inspect(created, "{{.Image}}") != image:
            raise NativeRestoreError("NATIVE_RESOURCE_OWNERSHIP_FAILED")
        return created

    def start(self, resource: _Resource, *, attach: bool = False) -> str:
        if not self.owned(resource):
            raise NativeRestoreError("NATIVE_RESOURCE_OWNERSHIP_FAILED")
        arguments = ["container", "start"]
        if attach:
            arguments.append("--attach")
        return self.command([*arguments, resource.identifier]) or ""

    def state(self, resource: _Resource) -> dict[str, Any]:
        raw = self.inspect(resource, "{{json .State}}")
        try:
            state = json.loads(raw) if raw else None
        except ValueError:
            state = None
        if not isinstance(state, dict):
            raise NativeRestoreError("NATIVE_DOCKER_RESPONSE_INVALID")
        return state

    def stop(self, resource: _Resource) -> None:
        if not self.owned(resource):
            raise NativeRestoreError("NATIVE_RESOURCE_OWNERSHIP_FAILED")
        self.command(["container", "stop", "--time=20", resource.identifier])
        state = self.state(resource)
        if (
            state.get("Running") is not False
            or state.get("OOMKilled") is not False
            or state.get("Dead") is not False
            or type(state.get("ExitCode")) is not int
            or state["ExitCode"] not in {0, 143}
            or self.inspect(resource, "{{.HostConfig.RestartPolicy.Name}}") != "no"
        ):
            raise NativeRestoreError("NATIVE_SOURCE_NOT_CLEANLY_QUIESCED")

    def cleanup(self) -> bool:
        complete = True
        self.cleanup_deadline = time.monotonic() + 40
        # All containers go first; never remove a mounted volume or use a prune command.
        ordered = sorted(reversed(self.resources), key=lambda item: item.kind != "container")
        for resource in ordered:
            try:
                if self.inspect(resource, "{{.Name}}", cleanup=True) is None:
                    continue
                if not self.owned(resource, cleanup=True):
                    complete = False
                    continue
                arguments = [resource.kind, "rm"]
                if resource.kind == "container":
                    arguments.append("--force")
                self.command([*arguments, resource.identifier or resource.name], cleanup=True)
                if self.inspect(resource, "{{.Name}}", cleanup=True) is not None:
                    complete = False
            except NativeRestoreError:
                complete = False
        return complete


def _image(fixture: _DockerFixture) -> tuple[str, str, tuple[str, ...]]:
    context = fixture.environment.get("DOCKER_CONTEXT")
    host = fixture.environment.get("DOCKER_HOST") if not context else None
    if host is None:
        host = fixture.command(["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
    if not host or not host.startswith("unix:///") or any(c in host for c in "\n\r"):
        raise NativeRestoreError("NATIVE_LOCAL_DOCKER_REQUIRED")
    version = fixture.command(["version", "--format", "{{.Server.Version}}"])
    if version is None or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", version):
        raise NativeRestoreError("NATIVE_DOCKER_VERSION_INVALID")
    return _local_image(fixture, SILO_IMAGE)


def _local_image(fixture: _DockerFixture, image_ref: str) -> tuple[str, str, tuple[str, ...]]:
    image_id = fixture.command(["image", "inspect", "--format", "{{.Id}}", image_ref])
    architecture = fixture.command(["image", "inspect", "--format", "{{.Architecture}}", image_ref])
    digests_raw = fixture.command(
        ["image", "inspect", "--format", "{{json .RepoDigests}}", image_ref]
    )
    try:
        digests = json.loads(digests_raw) if digests_raw else None
    except ValueError:
        digests = None
    if (
        image_id is None
        or not _IMAGE_ID.fullmatch(image_id)
        or architecture not in {"amd64", "arm64"}
        or not isinstance(digests, list)
        or not digests
        or len(digests) > 10
        or any(
            not isinstance(digest, str)
            or not re.fullmatch(r"[A-Za-z0-9./_-]+@sha256:[0-9a-f]{64}", digest)
            for digest in digests
        )
    ):
        raise NativeRestoreError("NATIVE_PINNED_IMAGE_UNAVAILABLE")
    return image_id, architecture, tuple(digests)


def _mount(volume: _Resource, destination: str, *, readonly: bool = False) -> list[str]:
    suffix = ",readonly" if readonly else ""
    return [
        "--mount",
        f"type=volume,src={volume.name},dst={destination},volume-nocopy{suffix}",
    ]


def _helper(
    fixture: _DockerFixture,
    image_id: str,
    role: str,
    mounts: list[str],
    program: str,
) -> str:
    resource = fixture.container(
        role,
        image_id,
        [
            "--network=none",
            "--entrypoint=/bin/sh",
            "--read-only",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=16m",
            # Override the image VOLUME so Docker creates no unlabelled anonymous
            # database volume. No PostgreSQL entrypoint or server is ever run.
            "--tmpfs=/var/lib/postgresql/data:rw,noexec,nosuid,size=1m",
            *mounts,
        ],
        ["-ec", program],
    )
    output = fixture.start(resource, attach=True)
    state = fixture.state(resource)
    if state.get("Running") is not False or state.get("ExitCode") != 0 or state.get("OOMKilled"):
        raise NativeRestoreError("NATIVE_VOLUME_COPY_FAILED")
    return output


def _curl_quote(value: str) -> str:
    if len(value) > 2 * 1024 * 1024 or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise NativeRestoreError("NATIVE_HTTP_REQUEST_INVALID")
    return (
        '"'
        + value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        + '"'
    )


class _RawHTTP(io.BytesIO):
    def stream(self, amt: int = 1024, decode_content: bool = False) -> Iterator[bytes]:
        while chunk := self.read(amt):
            yield chunk


class _DockerLoopbackSession:
    """Test-profile-only signed S3 relay, not a generic Docker/HTTP executor."""

    def __init__(self, fixture: _DockerFixture, container: _Resource) -> None:
        self._fixture = fixture
        self._container = container

    def close(self) -> None:
        pass

    def send(self, request: AWSPreparedRequest) -> AWSResponse:
        parsed = urlsplit(request.url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.port != 9000
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or request.method not in {"GET", "PUT", "DELETE", "HEAD"}
        ):
            raise NativeRestoreError("NATIVE_HTTP_ENDPOINT_INVALID")
        config = [
            "silent",
            "show-error",
            "include",
            'proxy = ""',
            'noproxy = "*"',
            'proto = "=http"',
            'max-redirs = "0"',
            'connect-timeout = "1"',
            'max-time = "3"',
            'max-filesize = "2097152"',
            "url = " + _curl_quote(request.url),
            "request = " + _curl_quote(request.method),
        ]
        for key, value in request.headers.items():
            text = value.decode("ascii") if isinstance(value, bytes) else value
            if any(c in key + text for c in "\r\n"):
                raise NativeRestoreError("NATIVE_HTTP_REQUEST_INVALID")
            config.append("header = " + _curl_quote(key + ": " + text))
        body = request.body
        if body is not None:
            if hasattr(body, "read"):
                body = body.read(2 * 1024 * 1024 + 1)
            if isinstance(body, bytes):
                body = body.decode("ascii")
            if not isinstance(body, str):
                raise NativeRestoreError("NATIVE_HTTP_REQUEST_INVALID")
            config.append("data-binary = " + _curl_quote(body))
        wire = self._fixture.raw_command(
            [
                "container",
                "exec",
                "--interactive",
                self._container.identifier,
                "curl",
                "--disable",
                "--config",
                "-",
            ],
            input_data=("\n".join(config) + "\n").encode("ascii"),
        )
        while True:
            header, separator, wire = wire.partition(b"\r\n\r\n")
            if not separator or len(header) > 65_536:
                raise NativeRestoreError("NATIVE_HTTP_RESPONSE_INVALID")
            lines = header.decode("iso-8859-1").split("\r\n")
            status_parts = lines[0].split(" ", 2)
            if len(status_parts) < 2 or not status_parts[1].isdigit():
                raise NativeRestoreError("NATIVE_HTTP_RESPONSE_INVALID")
            status_code = int(status_parts[1])
            if status_code >= 200:
                break
        headers = HTTPHeaders()
        for line in lines[1:]:
            key, separator_text, value = line.partition(":")
            if not separator_text:
                raise NativeRestoreError("NATIVE_HTTP_RESPONSE_INVALID")
            headers[key.strip()] = value.strip()
        return AWSResponse(request.url, status_code, headers, _RawHTTP(wire))


class _HTTPSession(Protocol):
    def close(self) -> None: ...

    def send(self, request: AWSPreparedRequest) -> AWSResponse: ...


class _Endpoint(Protocol):
    http_session: _HTTPSession


class _S3Internals(Protocol):
    _endpoint: _Endpoint


def _server(
    fixture: _DockerFixture,
    image_id: str,
    role: str,
    volume: _Resource,
    access_key: str,
    secret_key: str,
) -> tuple[_Resource, S3Client]:
    resource = fixture.container(
        role,
        image_id,
        [
            "--network=none",
            "--env=MINIO_ROOT_USER",
            "--env=MINIO_ROOT_PASSWORD",
            "--env=MINIO_BROWSER=off",
            *_mount(volume, "/data"),
        ],
        ["server", "/data", "--console-address", ":9001"],
        environment={"MINIO_ROOT_USER": access_key, "MINIO_ROOT_PASSWORD": secret_key},
    )
    fixture.start(resource)
    if fixture.inspect(resource, "{{.HostConfig.NetworkMode}}") != "none" or fixture.inspect(
        resource, "{{json .HostConfig.PortBindings}}"
    ) not in {"{}", "null"}:
        raise NativeRestoreError("NATIVE_NETWORK_ISOLATION_REQUIRED")
    client: S3Client = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:9000",
        region_name="us-east-1",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(
            signature_version="s3v4",
            connect_timeout=1,
            read_timeout=2,
            retries={"mode": "standard", "total_max_attempts": 1},
            proxies={},
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )
    # Only this synthetic fixture replaces botocore's HTTP session. The signed
    # request is relayed via stdin to the classic image's curl on container
    # loopback; no host port, bridge network or credential-bearing argv exists.
    endpoint = cast(_S3Internals, client)._endpoint
    endpoint.http_session.close()
    endpoint.http_session = _DockerLoopbackSession(fixture, resource)
    ready_deadline = min(fixture.deadline, time.monotonic() + 40)
    while time.monotonic() < ready_deadline:
        try:
            # Listener readiness alone does not prove that IAM/storage is loaded.
            client.list_buckets()
            return resource, client
        except (BotoCoreError, ClientError, NativeRestoreError) as error:
            if isinstance(error, NativeRestoreError) and error.code != (
                "NATIVE_DOCKER_COMMAND_FAILED"
            ):
                client.close()
                raise
            if fixture.state(resource).get("Running") is not True:
                client.close()
                raise NativeRestoreError("NATIVE_SILO_START_FAILED") from None
            time.sleep(0.15)
    client.close()
    raise NativeRestoreError("NATIVE_SILO_READY_TIMEOUT")


def _version(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 1024
        or value == "null"
        or any(ord(c) < 33 or ord(c) > 126 for c in value)
    ):
        raise NativeRestoreError("NATIVE_VERSION_ID_INVALID")
    return value


def _versions(
    client: S3Client, bucket: str
) -> tuple[tuple[NativeVersionEvidence, ...], tuple[NativeMarkerEvidence, ...]]:
    listed = client.list_object_versions(Bucket=bucket, MaxKeys=100)
    versions = listed.get("Versions", [])
    markers = listed.get("DeleteMarkers", [])
    if listed.get("IsTruncated") or len(versions) + len(markers) > 20:
        raise NativeRestoreError("NATIVE_CENSUS_LIMIT")
    result = []
    for version in versions:
        key = version["Key"]
        version_id = _version(version.get("VersionId"))
        response = client.get_object(Bucket=bucket, Key=key, VersionId=version_id)
        body = response["Body"]
        try:
            data = body.read(2 * 1024 * 1024 + 1)
        finally:
            body.close()
        if (
            len(data) > 2 * 1024 * 1024
            or len(data) != response.get("ContentLength")
            or response.get("VersionId") != version_id
            or version.get("Size") != len(data)
        ):
            raise NativeRestoreError("NATIVE_VERSION_CONTENT_INVALID")
        tagged = client.get_object_tagging(Bucket=bucket, Key=key, VersionId=version_id)
        result.append(
            NativeVersionEvidence(
                key=key,
                version_id=version_id,
                sha256=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                content_type=response.get("ContentType", ""),
                metadata=dict(response.get("Metadata", {})),
                tags=tuple(sorted((tag["Key"], tag["Value"]) for tag in tagged.get("TagSet", []))),
                etag=response.get("ETag", ""),
                last_modified=version["LastModified"].astimezone(UTC).isoformat(),
                is_latest=version["IsLatest"],
            )
        )
    marker_result = tuple(
        NativeMarkerEvidence(
            key=marker["Key"],
            version_id=_version(marker.get("VersionId")),
            last_modified=marker["LastModified"].astimezone(UTC).isoformat(),
            is_latest=marker["IsLatest"],
        )
        for marker in markers
    )
    # Preserve the provider's per-key version/marker listing order as evidence too.
    return tuple(result), marker_result


def _deleted(client: S3Client, bucket: str, marker: NativeMarkerEvidence) -> None:
    for explicit, expected_status in [(False, 404), (True, 405)]:
        try:
            if explicit:
                response = client.get_object(
                    Bucket=bucket, Key=marker.key, VersionId=marker.version_id
                )
            else:
                response = client.get_object(Bucket=bucket, Key=marker.key)
        except ClientError as error:
            metadata = error.response.get("ResponseMetadata", {})
            headers = metadata.get("HTTPHeaders", {})
            if (
                metadata.get("HTTPStatusCode") != expected_status
                or headers.get("x-amz-delete-marker") != "true"
                or headers.get("x-amz-version-id") != marker.version_id
            ):
                raise NativeRestoreError("NATIVE_DELETE_MARKER_MISMATCH") from None
        else:
            response["Body"].close()
            raise NativeRestoreError("NATIVE_DELETE_MARKER_MISSING")


def _range(client: S3Client, bucket: str, version: NativeVersionEvidence) -> None:
    response = client.get_object(
        Bucket=bucket,
        Key=version.key,
        VersionId=version.version_id,
        IfMatch=version.etag,
        Range="bytes=0-15",
    )
    body = response["Body"]
    try:
        data = body.read(17)
    finally:
        body.close()
    if (
        len(data) != 16
        or response.get("VersionId") != version.version_id
        or response.get("ContentRange") != f"bytes 0-15/{version.size_bytes}"
    ):
        raise NativeRestoreError("NATIVE_RANGE_READ_MISMATCH")


def _evidence_path(path: Path | None, drill_id: str) -> Path:
    path = Path(f"/private/tmp/cfa-native-silo-restore-{drill_id}.json") if path is None else path
    if (
        path.parent != Path("/private/tmp")
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.json", path.name)
        or path.exists()
        or path.is_symlink()
    ):
        raise NativeRestoreError("NATIVE_EVIDENCE_PATH_UNSAFE", drill_id)
    return path


def _write_evidence(path: Path, document: dict[str, Any]) -> None:
    encoded = json.dumps(document, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    if len(encoded) > 128 * 1024:
        raise NativeRestoreError("NATIVE_EVIDENCE_LIMIT")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "wb") as file:
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        raise NativeRestoreError("NATIVE_EVIDENCE_WRITE_FAILED") from None


def _run_native_silo_restore(*, evidence_path: Path | None = None) -> NativeRestoreEvidence:
    """Prove old version retrieval on fresh, synthetic same-image Silo resources.

    Docker authority is required. This function accepts no source container,
    source volume, host path, image, endpoint, real backup or credential override.
    Fixture credentials exist only for the duration of the isolated drill.
    """
    drill_id = uuid4().hex
    path = _evidence_path(evidence_path, drill_id)
    started_at = datetime.now(UTC)
    started = time.monotonic()
    fixture = _DockerFixture(drill_id, started + 240)
    clients: list[S3Client] = []
    failure: NativeRestoreError | None = None
    evidence: NativeRestoreEvidence | None = None
    stage = "image-validation"
    try:
        image_id, architecture, digests = _image(fixture)
        tool_id, tool_architecture, tool_digests = _local_image(fixture, ARCHIVE_TOOL_IMAGE)
        if tool_architecture != architecture:
            raise NativeRestoreError("NATIVE_ARCHIVE_TOOL_ARCHITECTURE_MISMATCH")
        tool_probe = _helper(
            fixture, tool_id, "archive-tool-check", [], "command -v tar\ntar --version"
        )
        tool_lines = tool_probe.splitlines()
        if (
            len(tool_lines) < 2
            or tool_lines[0] not in {"/usr/bin/tar", "/bin/tar"}
            or not tool_lines[1].startswith("tar (GNU tar) ")
        ):
            raise NativeRestoreError("NATIVE_GNU_TAR_REQUIRED")
        stage = "resource-creation"
        source_volume = fixture.create("volume", "source-data")
        archive_volume = fixture.create("volume", "archive-data")
        restore_volume = fixture.create("volume", "restore-data")
        access_key = "cfa" + secrets.token_hex(10)
        secret_key = secrets.token_urlsafe(40)
        stage = "source-start"
        source, client = _server(fixture, image_id, "source", source_volume, access_key, secret_key)
        clients.append(client)
        stage = "synthetic-source-population"
        bucket = "cfa-drill-" + drill_id
        client.create_bucket(Bucket=bucket)
        client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        client.put_bucket_tagging(
            Bucket=bucket,
            Tagging={"TagSet": [{"Key": "purpose", "Value": "synthetic-native-restore"}]},
        )
        first_key = f"artifacts/{uuid4()}/{uuid4()}"
        large_key = f"artifacts/{uuid4()}/{uuid4()}"
        for index, payload in enumerate([b"region,revenue\nWest,1\n", b"region,revenue\nWest,2\n"]):
            client.put_object(
                Bucket=bucket,
                Key=first_key,
                Body=payload,
                ContentType="text/csv",
                Metadata={"drill": drill_id, "revision": str(index + 1)},
                Tagging=f"purpose=synthetic&revision={index + 1}",
            )
        # Exercise both inline storage and actual data fragments in the native namespace.
        client.put_object(
            Bucket=bucket,
            Key=large_key,
            Body=b"region,revenue\n" + b"West,1234567890\n" * 40_000,
            ContentType="text/csv",
            Metadata={"drill": drill_id, "revision": "large"},
            Tagging="purpose=synthetic&revision=large",
        )
        client.delete_object(Bucket=bucket, Key=first_key)
        stage = "source-version-verification"
        baseline, markers = _versions(client, bucket)
        if len(baseline) != 3 or len(markers) != 1 or not markers[0].is_latest:
            raise NativeRestoreError("NATIVE_BASELINE_INVALID")
        _deleted(client, bucket, markers[0])
        large_version = next(version for version in baseline if version.key == large_key)
        _range(client, bucket, large_version)
        versioning = client.get_bucket_versioning(Bucket=bucket)
        tags = client.get_bucket_tagging(Bucket=bucket)["TagSet"]
        client.close()
        stage = "source-quiescence"
        fixture.stop(source)
        stage = "native-capture"
        output = _helper(
            fixture,
            tool_id,
            "capture",
            [*_mount(source_volume, "/source", readonly=True), *_mount(archive_volume, "/archive")],
            _CAPTURE,
        )
        lines = output.splitlines()
        if (
            len(lines) != 2
            or not re.fullmatch(r"[0-9a-f]{64}  /archive/native\.tar", lines[0])
            or not lines[1].isdigit()
            or not 0 < int(lines[1]) <= _MAX_ARCHIVE_BYTES
        ):
            raise NativeRestoreError("NATIVE_ARCHIVE_INVALID")
        archive_sha256 = lines[0].split()[0]
        archive_size = int(lines[1])
        stage = "native-extraction"
        _helper(
            fixture,
            tool_id,
            "extract",
            [
                *_mount(archive_volume, "/archive", readonly=True),
                *_mount(restore_volume, "/restore"),
            ],
            _RESTORE,
        )
        stage = "restored-start"
        _, restored = _server(fixture, image_id, "restored", restore_volume, access_key, secret_key)
        clients.append(restored)
        stage = "restored-version-verification"
        recovered_versions, recovered_markers = _versions(restored, bucket)
        if recovered_versions != baseline or recovered_markers != markers:
            raise NativeRestoreError("NATIVE_VERSION_CENSUS_MISMATCH")
        recovered_config = restored.get_bucket_versioning(Bucket=bucket)
        if recovered_config.get("Status") != versioning.get("Status") or versioning.get(
            "Status"
        ) != ("Enabled"):
            raise NativeRestoreError("NATIVE_BUCKET_METADATA_MISMATCH")
        if restored.get_bucket_tagging(Bucket=bucket)["TagSet"] != tags:
            raise NativeRestoreError("NATIVE_BUCKET_METADATA_MISMATCH")
        _deleted(restored, bucket, markers[0])
        _range(restored, bucket, large_version)
        stage = "post-restore-write"
        probe = restored.put_object(
            Bucket=bucket, Key="post-restore-probe", Body=b"synthetic probe"
        )
        probe_response = restored.get_object(
            Bucket=bucket, Key="post-restore-probe", VersionId=_version(probe.get("VersionId"))
        )
        try:
            if probe_response["Body"].read(16) != b"synthetic probe":
                raise NativeRestoreError("NATIVE_POST_RESTORE_WRITE_FAILED")
        finally:
            probe_response["Body"].close()
        evidence = NativeRestoreEvidence(
            format_version="conceptflowai-native-restore-evidence-v1",
            drill_id=drill_id,
            profile=PROFILE,
            started_at=started_at.isoformat(),
            completed_at=datetime.now(UTC).isoformat(),
            duration_seconds=round(time.monotonic() - started, 3),
            image_ref=SILO_IMAGE,
            image_id=image_id,
            image_repo_digests=digests,
            image_architecture=architecture,
            archive_tool_image_ref=ARCHIVE_TOOL_IMAGE,
            archive_tool_image_id=tool_id,
            archive_tool_repo_digests=tool_digests,
            archive_size_bytes=archive_size,
            archive_sha256=archive_sha256,
            versions=baseline,
            delete_markers=markers,
            checks=(
                "SYNTHETIC_RESOURCES_ONLY",
                "NETWORK_NONE_CONTAINER_LOOPBACK_ONLY",
                "SOURCE_STORAGE_PROCESS_CLEANLY_STOPPED",
                "COMPLETE_NATIVE_NAMESPACE_WITH_INTERNAL_METADATA",
                "ARCHIVE_AND_EXTRACTED_TREE_COMPARED_OFFLINE",
                "SAME_IMMUTABLE_IMAGE_ID",
                "ORIGINAL_VERSION_IDS_SIZE_SHA256_AND_ORDER",
                "CONTENT_TYPE_USER_METADATA_AND_TAGS",
                "DELETE_MARKERS_AND_LATEST_DELETED_STATE",
                "BUCKET_VERSIONING_AND_TAGS",
                "CONDITIONAL_RANGE_READ",
                "POST_RESTORE_WRITE",
            ),
            remaining_gates=(
                "REAL_BACKUP_CAPTURE_NOT_TESTED",
                "DATABASE_RESTORE_NOT_TESTED",
                "EXTERNAL_ENCRYPTION_AND_KEY_RECOVERY_NOT_TESTED",
                "MULTI_DRIVE_CLUSTER_IAM_KMS_NOT_TESTED",
                "OLD_DEPLOYMENT_FENCE_AND_EFFECT_RECONCILIATION_NOT_TESTED",
                "RPO_RTO_NOT_ESTABLISHED",
            ),
            resources_removed=True,
        )
    except NativeRestoreError as error:
        failure = error
    except (Exception, KeyboardInterrupt):
        failure = NativeRestoreError("NATIVE_DRILL_FAILED")
    finally:
        failed_operation = fixture.last_operation
        for opened in clients:
            opened.close()
        cleaned = fixture.cleanup()
    if not cleaned:
        failure = NativeRestoreError("NATIVE_RESOURCE_CLEANUP_INCOMPLETE")
    if failure is not None or evidence is None:
        code = failure.code if failure is not None else "NATIVE_DRILL_FAILED"
        _write_evidence(
            path,
            {
                "format_version": "conceptflowai-native-restore-evidence-v1",
                "drill_id": drill_id,
                "status": "failed",
                "code": code,
                "stage": stage,
                "operation": failed_operation,
                "resources_removed": cleaned,
            },
        )
        raise NativeRestoreError(code, drill_id, cleanup_complete=cleaned) from None
    evidence = replace(
        evidence,
        completed_at=datetime.now(UTC).isoformat(),
        duration_seconds=round(time.monotonic() - started, 3),
    )
    _write_evidence(path, {"status": "passed", **evidence.as_dict()})
    return evidence


def run_native_silo_restore(*, evidence_path: Path | None = None) -> NativeRestoreEvidence:
    """Run the synthetic operator drill in a dedicated process, never an API worker.

    SDK debug logging is disabled for this standalone operation and restored on
    exit: even an operator's DEBUG configuration must not log fixture credentials
    or signed request headers. The safe evidence is the operation's output.
    """
    previous = logging.root.manager.disable
    logging.disable(max(previous, logging.CRITICAL))
    try:
        return _run_native_silo_restore(evidence_path=evidence_path)
    finally:
        logging.disable(previous)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    arguments = parser.parse_args(argv)
    try:
        evidence = run_native_silo_restore(evidence_path=arguments.evidence)
    except NativeRestoreError as error:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "code": error.code,
                    "drill_id": error.drill_id,
                    "resources_removed": error.cleanup_complete,
                }
            )
        )
        return 1
    print(json.dumps({"status": "passed", **evidence.as_dict()}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
