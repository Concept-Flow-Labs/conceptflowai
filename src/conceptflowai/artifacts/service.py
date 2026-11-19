"""Artifact lifecycle commands; network work occurs outside database transactions."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from conceptflowai.artifacts.formats import CSV_MEDIA_TYPE, XLSX_MEDIA_TYPE
from conceptflowai.artifacts.repository import (
    ArtifactExpiredError,
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactRepository,
)
from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.storage import ObjectStorage, SignedUpload, StorageMissing
from conceptflowai.artifacts.worksheet_preview import worksheet_preview
from conceptflowai.config import Settings


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    workspace_id: UUID
    file_name: str = Field(min_length=5, max_length=200)
    media_type: Literal[
        "text/csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    ]
    size_bytes: int = Field(gt=0, le=26_214_400)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("file_name")
    @classmethod
    def valid_file_name(cls, value: str) -> str:
        if (
            not value.lower().endswith((".csv", ".xlsx"))
            or "/" in value
            or "\\" in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError("Use a CSV or XLSX filename without paths or control characters")
        return value

    @model_validator(mode="after")
    def matching_format(self) -> "UploadRequest":
        expected = ".xlsx" if self.media_type == XLSX_MEDIA_TYPE else ".csv"
        if not self.file_name.lower().endswith(expected):
            raise ValueError("The filename extension must match its CSV or XLSX content type")
        return self


class ArtifactFileError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class Reservation:
    artifact: ArtifactRecord
    upload: SignedUpload | None


class ArtifactService:
    def __init__(
        self, settings: Settings, repository: ArtifactRepository, storage: ObjectStorage
    ) -> None:
        self.settings, self.repository, self.storage = settings, repository, storage

    def reserve(self, user_id: UUID, request: UploadRequest, key: str) -> Reservation:
        if request.size_bytes > self.settings.upload_max_bytes:
            raise ArtifactFileError("FILE_TOO_LARGE", "Choose a smaller CSV file.", 413)
        payload = request.model_dump(mode="json")
        request_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        # Verify the storage security profile before minting a bearer upload URL.
        self.storage.check_ready()
        artifact = self.repository.reserve(
            user_id,
            request.workspace_id,
            request.file_name,
            request.media_type,
            request.size_bytes,
            request.sha256,
            key,
            request_hash,
            self.settings.artifact_upload_ttl_seconds,
            self.settings.artifact_retention_days * 86_400,
        )

        def sign(current: ArtifactRecord) -> Reservation:
            upload = None
            if current.state == "UPLOADING":
                ttl = int((current.upload_expires_at - datetime.now(UTC)).total_seconds())
                if ttl < 1:
                    raise ArtifactExpiredError
                upload = self.storage.presign_upload(
                    current.object_key,
                    current.expected_size_bytes,
                    current.media_type,
                    current.expected_sha256,
                    ttl,
                )
            return Reservation(current, upload)

        return self.repository.authorized_local(user_id, artifact.id, sign)

    def get(self, user_id: UUID, artifact_id: UUID) -> ArtifactRecord:
        artifact = self.repository.get(user_id, artifact_id)
        if artifact is None:
            raise ArtifactNotFoundError
        now = datetime.now(UTC)
        if (
            artifact.expires_at <= now
            or artifact.state == "EXPIRED"
            or (artifact.state == "UPLOADING" and artifact.upload_expires_at <= now)
        ):
            raise ArtifactExpiredError
        return artifact

    def complete(self, user_id: UUID, artifact_id: UUID) -> ArtifactRecord:
        artifact = self.get(user_id, artifact_id)
        if artifact.origin != "UPLOAD":
            raise ArtifactFileError(
                "UPLOAD_NOT_SUPPORTED", "Generated files are published by their producing step."
            )
        if artifact.state in {"SCAN_PENDING", "SCANNING", "READY"}:
            return self.repository.finalize(user_id, artifact_id, artifact.object_version_id or "")
        if artifact.state != "UPLOADING":
            raise ArtifactFileError(
                "ARTIFACT_REJECTED", "Upload a corrected file with a new reservation.", 422
            )
        if artifact.upload_expires_at <= datetime.now(UTC):
            raise ArtifactExpiredError
        self.storage.check_ready()
        try:
            uploaded = self.storage.head(artifact.object_key)
        except StorageMissing:
            raise ArtifactFileError(
                "UPLOAD_INCOMPLETE", "Upload the CSV before completing this reservation."
            ) from None
        if uploaded.size_bytes != artifact.expected_size_bytes:
            raise ArtifactFileError(
                "UPLOAD_SIZE_MISMATCH", "The uploaded size does not match the reservation.", 422
            )
        if uploaded.media_type != artifact.media_type:
            raise ArtifactFileError(
                "UPLOAD_TYPE_MISMATCH", "Use the content type returned with the upload URL.", 422
            )
        return self.repository.finalize(user_id, artifact_id, uploaded.version_id)

    @staticmethod
    def _ready(artifact: ArtifactRecord) -> None:
        if artifact.state == "REJECTED":
            raise ArtifactFileError(
                "ARTIFACT_REJECTED", "File validation failed. Upload a corrected CSV.", 422
            )
        if artifact.state != "READY":
            raise ArtifactFileError("ARTIFACT_NOT_READY", "The file is still awaiting validation.")

    def preview(
        self,
        user_id: UUID,
        artifact_id: UUID,
        sheet_name: str | None = None,
        header_row: int = 1,
    ) -> dict[str, Any]:
        artifact = self.get(user_id, artifact_id)
        self._ready(artifact)
        assert artifact.preview is not None
        if sheet_name is None:
            if header_row != 1:
                raise ArtifactFileError("XLSX_SHEET_REQUIRED", "Select a worksheet first.", 422)
            return artifact.preview
        if artifact.media_type == CSV_MEDIA_TYPE:
            raise ArtifactFileError(
                "XLSX_SOURCE_REQUIRED", "Choose a validated XLSX workbook.", 422
            )
        try:
            return worksheet_preview(artifact.preview, sheet_name, header_row)
        except ScanRejected as error:
            raise ArtifactFileError(
                error.code,
                "Select a supported worksheet and a complete valid header row.",
                422,
            ) from None

    def download(self, user_id: UUID, artifact_id: UUID) -> tuple[str, int]:
        self._ready(self.get(user_id, artifact_id))
        self.storage.check_ready()

        def sign(artifact: ArtifactRecord) -> tuple[str, int]:
            if artifact.state == "EXPIRED" or artifact.expires_at <= datetime.now(UTC):
                raise ArtifactExpiredError
            self._ready(artifact)
            ttl = min(
                self.settings.artifact_download_ttl_seconds,
                int((artifact.expires_at - datetime.now(UTC)).total_seconds()),
            )
            if ttl < 1:
                raise ArtifactExpiredError
            assert artifact.object_version_id
            return self.storage.presign_download(
                artifact.object_key, artifact.object_version_id, artifact.file_name, ttl
            ), ttl

        return self.repository.authorized_local(user_id, artifact_id, sign)
