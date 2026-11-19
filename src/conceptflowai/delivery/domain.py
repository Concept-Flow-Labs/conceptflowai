"""Exact link-only report notices; no arbitrary recipients, bodies or attachments."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from conceptflowai.workflows.documents import canonical_hash

TEMPLATE_VERSION = "private-report-link-v1"
_LOCAL_PART = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}$")
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class DeliveryServiceError(ValueError):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.message, self.status = code, message, status


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class PrepareDeliveryRequest(StrictModel):
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    artifact_id: UUID | None = Field(default=None, strict=False)
    standing_authorization_id: UUID | None = Field(default=None, strict=False)


class DeliveryDecisionRequest(StrictModel):
    decision: Literal["approve", "deny"]
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class StandingAuthorizationRequest(StrictModel):
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    revision: int = Field(ge=1, le=2_147_483_647)
    execution_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expires_in_days: int = Field(default=7, ge=1, le=30)
    max_uses: int = Field(default=5, ge=1, le=100)
    daily_limit: int = Field(default=3, ge=1, le=20)
    allow_report_link_processing: Literal[True]

    @field_validator("allow_report_link_processing", mode="before")
    @classmethod
    def explicit_consent(cls, value: Any) -> Any:
        if type(value) is not bool or value is not True:
            raise ValueError("Explicit boolean consent is required")
        return value


def normalize_mailbox(value: str) -> str:
    """Conservative ASCII dot-atom profile; preserve case of the local part."""
    if (
        not isinstance(value, str)
        or not value.isascii()
        or len(value) > 254
        or value.count("@") != 1
    ):
        raise ValueError("Use one verified mailbox without a display name")
    local, domain = value.rsplit("@", 1)
    domain = domain.lower()
    if (
        not _LOCAL_PART.fullmatch(local)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or len(domain) > 253
        or "." not in domain
        or any(not _LABEL.fullmatch(label) for label in domain.split("."))
    ):
        raise ValueError("Use one verified mailbox without header or control characters")
    return local + "@" + domain


def report_notice(
    *,
    effect_id: UUID,
    run_id: UUID,
    workflow_name: str,
    sender: str,
    recipient: str,
    app_origin: str,
    created_at: datetime,
) -> dict[str, Any]:
    sender, recipient = normalize_mailbox(sender), normalize_mailbox(recipient)
    origin = urlsplit(app_origin)
    if (
        origin.scheme not in {"http", "https"}
        or not origin.hostname
        or origin.username
        or origin.password
        or origin.path not in {"", "/"}
        or origin.query
        or origin.fragment
        or (origin.scheme != "https" and origin.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError("Use an approved application origin")
    if (
        not workflow_name
        or len(workflow_name) > 200
        or any(ord(char) < 32 or ord(char) == 127 for char in workflow_name)
        or created_at.tzinfo is None
    ):
        raise ValueError("Use bounded report text and an explicit UTC instant")
    link = app_origin.rstrip("/") + "/app/runs/" + str(run_id)
    subject = (workflow_name + " · report ready")[:200]
    body = (
        f"Your report for {workflow_name} is ready.\n\n"
        f"Open the report in your private workspace:\n{link}\n\n"
        "Sign in with the account that created this report. "
        "The link does not grant access by itself.\n"
    )
    return {
        "template_version": TEMPLATE_VERSION,
        "sender": sender,
        "recipient": recipient,
        "subject": subject,
        "text_body": body,
        "html_body": None,
        "attachments": [],
        "app_link": link,
        "message_id": f"<cfa.{effect_id.hex}@{sender.rsplit('@', 1)[1]}>",
        "created_at": created_at.astimezone(UTC).isoformat(),
    }


def payload_hash(payload: dict[str, Any]) -> str:
    return canonical_hash(payload)


def notice_template(app_origin: str) -> dict[str, str]:
    run_id = UUID(int=0)
    example = report_notice(
        effect_id=UUID(int=0),
        run_id=run_id,
        workflow_name="Your workflow",
        sender="reports@example.invalid",
        recipient="owner@example.invalid",
        app_origin=app_origin,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return {
        "version": TEMPLATE_VERSION,
        "subject": example["subject"],
        "text_body": example["text_body"].replace(str(run_id), "{run_id}"),
        "app_link_pattern": example["app_link"].replace(str(run_id), "{run_id}"),
    }
