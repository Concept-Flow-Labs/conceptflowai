"""Synthetic send-only HTTP wire fixtures; no email accounts or real sends."""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from conceptflowai.delivery.mail_types import (
    MAX_MAIL_RESPONSE_BYTES,
    DeliveryOutcome,
    MailAttachment,
    MailPayload,
    MailProfile,
    SendRequest,
)
from conceptflowai.delivery.transports import HttpMailTransport
from conceptflowai.delivery.transports_message import mime_message

PAYLOAD = MailPayload(
    sender="reports@example.test",
    recipient="verified@example.test",
    subject="Synthetic café report",
    text_body="Your synthetic report is ready.\nhttps://app.example.test/app/artifacts/report",
    message_id="<synthetic-effect@example.test>",
    created_at=datetime(2026, 11, 19, 12, tzinfo=UTC),
)
REQUEST = SendRequest(PAYLOAD, effect_key="synthetic-effect-123", timeout_seconds=1)
ENDPOINTS = {
    MailProfile.RESEND: "https://api.resend.com/emails",
    MailProfile.POSTMARK: "https://api.postmarkapp.com/email",
    MailProfile.SENDGRID: "https://api.sendgrid.com/v3/mail/send",
    MailProfile.MAILGUN: "https://api.mailgun.net/v3/mg.example.test/messages",
    MailProfile.SES_V2: "https://email.eu-central-1.amazonaws.com/v2/email/outbound-emails",
    MailProfile.GMAIL: "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
    MailProfile.GRAPH: "https://graph.microsoft.com/v1.0/users/operator%40example.test/sendMail",
}


def transport(profile: MailProfile = MailProfile.RESEND, **overrides: Any) -> HttpMailTransport:
    endpoint = overrides.pop("endpoint", ENDPOINTS[profile])
    options: dict[str, Any] = {
        "endpoint": endpoint,
        "sender": PAYLOAD.sender,
        "allowed_origins": (str(httpx.URL(endpoint).copy_with(path="")),),
    }
    if profile == MailProfile.SES_V2:
        options.update(
            aws_access_key="SYNTHETICACCESSKEY",
            aws_secret_key="synthetic-private-key",
            aws_session_token="synthetic-session-token",
            aws_region="eu-central-1",
        )
    else:
        options["api_key"] = "synthetic-private-key"
    return HttpMailTransport(profile, **{**options, **overrides})


def response(profile: MailProfile) -> httpx.Response:
    headers = {"request-id": "safe-request-123"}
    if profile == MailProfile.GRAPH:
        return httpx.Response(202, headers=headers)
    if profile == MailProfile.SENDGRID:
        return httpx.Response(202, headers={**headers, "x-message-id": "sendgrid-message-123"})
    if profile == MailProfile.POSTMARK:
        return httpx.Response(
            200, json={"ErrorCode": 0, "MessageID": "postmark-message-123"}, headers=headers
        )
    if profile == MailProfile.SES_V2:
        return httpx.Response(200, json={"MessageId": "ses-message-123"}, headers=headers)
    return httpx.Response(
        200,
        json={
            "id": "<mailgun-message@example.test>"
            if profile == MailProfile.MAILGUN
            else "message-123"
        },
        headers=headers,
    )


def parse_mime(encoded: bytes) -> Any:
    return BytesParser(policy=policy.default).parsebytes(encoded)


@pytest.mark.parametrize("profile", list(ENDPOINTS))
def test_explicit_native_http_profiles_submit_only_the_approved_payload(
    profile: MailProfile,
) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(profile)

    adapter = transport(profile, transport=httpx.MockTransport(handle))
    receipt = adapter.send(REQUEST)
    assert receipt.outcome == DeliveryOutcome.ACCEPTED
    assert receipt.request_id == "safe-request-123"
    assert not receipt.retryable and receipt.code is None
    assert len(seen) == 1 and str(seen[0].url) == ENDPOINTS[profile]
    wire = seen[0]
    assert wire.method == "POST" and wire.headers["accept-encoding"] == "identity"
    if profile == MailProfile.GRAPH:
        assert receipt.provider_message_id is None
        assert wire.headers["content-type"] == "text/plain"
        mime = parse_mime(base64.b64decode(wire.content))
        assert str(mime["To"]) == PAYLOAD.recipient
        assert mime.get_content().rstrip("\r\n") == PAYLOAD.text_body
    elif profile == MailProfile.MAILGUN:
        fields = parse_qs(wire.content.decode())
        assert fields["from"] == [PAYLOAD.sender] and fields["to"] == [PAYLOAD.recipient]
        assert fields["o:tracking"] == ["no"] and fields["o:tracking-opens"] == ["no"]
        assert fields["text"] == [PAYLOAD.text_body]
        assert (
            wire.headers["authorization"]
            == "Basic " + base64.b64encode(b"api:synthetic-private-key").decode()
        )
    else:
        body = json.loads(wire.content)
        if profile == MailProfile.RESEND:
            assert body["from"] == PAYLOAD.sender and body["to"] == [PAYLOAD.recipient]
            assert body["text"] == PAYLOAD.text_body
            assert wire.headers["idempotency-key"] == REQUEST.effect_key
            assert adapter.capabilities.idempotency_retention_seconds == 86_400
        elif profile == MailProfile.POSTMARK:
            assert body["From"] == PAYLOAD.sender and body["To"] == PAYLOAD.recipient
            assert body["TextBody"] == PAYLOAD.text_body and body["TrackOpens"] is False
            assert body["TrackLinks"] == "None"
            assert wire.headers["x-postmark-server-token"] == "synthetic-private-key"
        elif profile == MailProfile.SENDGRID:
            assert body["from"] == {"email": PAYLOAD.sender}
            assert body["personalizations"] == [{"to": [{"email": PAYLOAD.recipient}]}]
            assert body["content"] == [{"type": "text/plain", "value": PAYLOAD.text_body}]
            assert body["tracking_settings"]["open_tracking"]["enable"] is False
        else:
            if profile == MailProfile.SES_V2:
                assert body["Destination"] == {"ToAddresses": [PAYLOAD.recipient]}
                assert body["FromEmailAddress"] == PAYLOAD.sender
                encoded = base64.b64decode(body["Content"]["Raw"]["Data"])
                assert wire.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
                assert "/eu-central-1/ses/aws4_request" in wire.headers["authorization"]
                assert "SignedHeaders=" in wire.headers["authorization"]
                assert wire.headers["x-amz-security-token"] == "synthetic-session-token"
            else:
                encoded = base64.urlsafe_b64decode(body["raw"] + "=" * (-len(body["raw"]) % 4))
            mime = parse_mime(encoded)
            assert str(mime["From"]) == PAYLOAD.sender
            assert str(mime["To"]) == PAYLOAD.recipient
            assert str(mime["Message-ID"]) == PAYLOAD.message_id
            assert mime.get_content().rstrip("\r\n") == PAYLOAD.text_body
    if profile != MailProfile.RESEND:
        assert adapter.capabilities.idempotency_retention_seconds is None
        assert "idempotency-key" not in wire.headers
    assert "synthetic-private-key" not in repr(receipt) and "synthetic-private-key" not in repr(
        adapter
    )
    assert PAYLOAD.recipient not in repr(PAYLOAD) and PAYLOAD.text_body not in repr(REQUEST)


def test_mime_is_deterministic_and_contains_only_explicitly_approved_bytes() -> None:
    payload = replace(
        PAYLOAD,
        html_body="<p>Approved report</p>",
        attachments=(MailAttachment("report.pdf", "application/pdf", b"synthetic-pdf-bytes"),),
    )
    request = replace(REQUEST, payload=payload)
    first, second = mime_message(request, PAYLOAD.sender), mime_message(request, PAYLOAD.sender)
    assert first == second
    mime = parse_mime(first)
    assert (
        mime.get_body(preferencelist=("plain",)).get_payload(decode=True).decode()
        == PAYLOAD.text_body
    )
    attachments = list(mime.iter_attachments())
    assert len(attachments) == 1 and attachments[0].get_filename() == "report.pdf"
    assert attachments[0].get_payload(decode=True) == b"synthetic-pdf-bytes"
    assert (
        mime.get_body(preferencelist=("html",)).get_payload(decode=True)
        == b"<p>Approved report</p>"
    )


@pytest.mark.parametrize("profile", list(ENDPOINTS))
def test_attachment_bytes_are_inlined_without_any_implicit_fetch(profile: MailProfile) -> None:
    payload = replace(
        PAYLOAD,
        html_body="<p>Approved</p>",
        attachments=(MailAttachment("report.pdf", "application/pdf", b"synthetic-pdf-bytes"),),
    )
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(profile)

    receipt = transport(profile, transport=httpx.MockTransport(handle)).send(
        replace(REQUEST, payload=payload)
    )
    assert receipt.outcome == DeliveryOutcome.ACCEPTED and len(seen) == 1
    assert (
        b"synthetic-pdf-bytes" in seen[0].content
        or base64.b64encode(b"synthetic-pdf-bytes") in seen[0].content
        or profile in {MailProfile.SES_V2, MailProfile.GMAIL, MailProfile.GRAPH}
    )


def test_mailgun_multipart_preserves_approved_quoted_attachment_filename() -> None:
    payload = replace(
        PAYLOAD, attachments=(MailAttachment('quoted"report.pdf', "application/pdf", b"pdf"),)
    )
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(MailProfile.MAILGUN)

    transport(MailProfile.MAILGUN, transport=httpx.MockTransport(handle)).send(
        replace(REQUEST, payload=payload)
    )
    mime = parse_mime(
        b"Content-Type: "
        + seen[0].headers["content-type"].encode()
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + seen[0].content
    )
    attached = [
        part
        for part in mime.iter_parts()
        if part.get_param("name", header="content-disposition") == "attachment"
    ]
    assert len(attached) == 1 and attached[0].get_filename() == 'quoted"report.pdf'


@pytest.mark.parametrize(
    "profile,endpoint,region",
    [
        (MailProfile.SENDGRID, "https://api.eu.sendgrid.com/v3/mail/send", None),
        (MailProfile.MAILGUN, "https://api.eu.mailgun.net/v3/mg.example.test/messages", None),
        (MailProfile.MAILGUN, "https://api.au.mailgun.net/v3/mg.example.test/messages", None),
        (MailProfile.GRAPH, "https://graph.microsoft.com/v1.0/me/sendMail", None),
        (
            MailProfile.GMAIL,
            "https://gmail.googleapis.com/gmail/v1/users/operator%40example.test/messages/send",
            None,
        ),
        (
            MailProfile.SES_V2,
            "https://email.us-east-1.amazonaws.com/v2/email/outbound-emails",
            "us-east-1",
        ),
    ],
)
def test_operator_selected_region_and_account_endpoints_are_explicitly_preserved(
    profile: MailProfile,
    endpoint: str,
    region: str | None,
) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(profile)

    options = {"aws_region": region} if region is not None else {}
    adapter = transport(
        profile, endpoint=endpoint, transport=httpx.MockTransport(handle), **options
    )
    assert adapter.send(REQUEST).outcome == DeliveryOutcome.ACCEPTED
    assert len(seen) == 1 and str(seen[0].url) == endpoint


@pytest.mark.parametrize(
    "payload",
    [
        replace(PAYLOAD, sender="different@example.test"),
        replace(PAYLOAD, recipient="a@example.test,b@example.test"),
        replace(PAYLOAD, recipient="Bcc: other@example.test\r\n"),
        replace(PAYLOAD, recipient="display <other@example.test>"),
        replace(PAYLOAD, subject="Report\r\nBcc: other@example.test"),
        replace(PAYLOAD, text_body="\ud800"),
        replace(PAYLOAD, text_body="x" * 65_537),
        replace(PAYLOAD, created_at=datetime(2026, 11, 19)),
        replace(PAYLOAD, message_id="<bad\r\n@example.test>"),
        replace(PAYLOAD, attachments=(MailAttachment("../private", "text/plain", b"private"),)),
        replace(
            PAYLOAD,
            attachments=(MailAttachment("report", "application/pdf\r\nInjected: x", b"private"),),
        ),
        replace(
            PAYLOAD,
            attachments=(MailAttachment("report.pdf", "application/pdf", b"x" * 1_048_576),),
        ),
    ],
)
def test_invalid_or_unapproved_payload_is_rejected_before_io(payload: MailPayload) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return response(MailProfile.RESEND)

    receipt = transport(transport=httpx.MockTransport(handle)).send(
        replace(REQUEST, payload=payload)
    )
    assert receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and not calls
    assert not receipt.retryable


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 422, 429])
def test_definitive_rejection_does_not_become_unknown_or_automatically_retry(status: int) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json={"message": "synthetic-private-body"})

    receipt = transport(transport=httpx.MockTransport(handle)).send(REQUEST)
    assert receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and len(calls) == 1
    assert receipt.retryable is (status == 429)
    assert "private" not in repr(receipt)


@pytest.mark.parametrize("status", [202, 302, 307, 408, 409, 500, 503])
def test_uncertain_processing_never_blindly_retries_or_follows_redirect(status: int) -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            status,
            headers={"location": "https://unapproved.example/secret"},
            json={"error": "private"},
        )

    receipt = transport(transport=httpx.MockTransport(handle)).send(REQUEST)
    assert receipt.outcome == DeliveryOutcome.INDETERMINATE and not receipt.retryable
    assert len(calls) == 1 and "unapproved" not in repr(receipt)


@pytest.mark.parametrize(
    "name,expected",
    [
        ("invalid_idempotent_request", DeliveryOutcome.NOT_ACCEPTED),
        ("concurrent_idempotent_requests", DeliveryOutcome.INDETERMINATE),
    ],
)
def test_resend_idempotency_conflicts_are_distinguished(
    name: str, expected: DeliveryOutcome
) -> None:
    adapter = transport(
        transport=httpx.MockTransport(lambda _: httpx.Response(409, json={"name": name}))
    )
    assert adapter.send(REQUEST).outcome == expected


@pytest.mark.parametrize(
    "body",
    [
        b'{"id":"first","id":"second"}',
        b'{"id":"\\ud800"}',
        b'{"id":"\xff"}',
        b'{"id":"valid","n":1e999}',
        b'{"id":"valid","n":NaN}',
        b'{"id":"https://unapproved.example/secret"}',
        b'{"id":true}',
        b"[]",
        b'{"nested":' + b"[" * 33 + b"0" + b"]" * 33 + b"}",
    ],
)
def test_ambiguous_success_body_is_unknown_without_leaking_or_resending(body: bytes) -> None:
    adapter = transport(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, content=body, headers={"content-type": "application/json"}
            )
        )
    )
    receipt = adapter.send(REQUEST)
    assert receipt.outcome == DeliveryOutcome.INDETERMINATE and not receipt.retryable
    assert "unapproved" not in repr(receipt)


@pytest.mark.parametrize(
    "headers,body",
    [
        ({"content-encoding": "gzip"}, b"bad"),
        ({"content-length": "9" * 5000}, b"{}"),
        ({}, b"x" * (MAX_MAIL_RESPONSE_BYTES + 1)),
    ],
)
def test_response_bounds_preserve_uncertainty(headers: dict[str, str], body: bytes) -> None:
    adapter = transport(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))
        )
    )
    assert adapter.send(REQUEST).outcome == DeliveryOutcome.INDETERMINATE


def test_postmark_http_200_with_error_is_rejection() -> None:
    adapter = transport(
        MailProfile.POSTMARK,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"ErrorCode": 300, "Message": "private"})
        ),
    )
    assert adapter.send(REQUEST).outcome == DeliveryOutcome.NOT_ACCEPTED


@pytest.mark.parametrize("code", [100, 101, 9999])
def test_postmark_processing_error_does_not_claim_definitive_rejection(code: int) -> None:
    adapter = transport(
        MailProfile.POSTMARK,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"ErrorCode": code, "Message": "private"})
        ),
    )
    assert adapter.send(REQUEST).outcome == DeliveryOutcome.INDETERMINATE


def test_confirmed_http_acceptance_survives_transport_cleanup_failure() -> None:
    class FailingClose(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return response(MailProfile.GRAPH)

        async def aclose(self) -> None:
            raise httpx.ConnectError("synthetic-private-close-error")

    receipt = transport(MailProfile.GRAPH, transport=FailingClose()).send(REQUEST)
    assert receipt.outcome == DeliveryOutcome.ACCEPTED


@pytest.mark.parametrize("profile", list(ENDPOINTS))
def test_operator_endpoint_policy_cannot_be_repointed(profile: MailProfile) -> None:
    with pytest.raises(ValueError) as error:
        transport(profile, endpoint="https://unapproved.example/private")
    assert "unapproved" not in str(error.value) and "private" not in str(error.value)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://api.resend.com/emails",
        "https://api.resend.com:0/emails",
        "https://user:private@api.resend.com/emails",
        "https://api.resend.com/emails?key=private",
        "https://api.resend.com/emails#private",
        "https://api.resend.com/%65mails",
    ],
)
def test_noncanonical_or_non_tls_endpoints_are_rejected(endpoint: str) -> None:
    with pytest.raises(ValueError):
        transport(endpoint=endpoint)


@pytest.mark.parametrize(
    "error_type,expected",
    [
        (httpx.ConnectError, DeliveryOutcome.NOT_ACCEPTED),
        (httpx.ReadError, DeliveryOutcome.INDETERMINATE),
    ],
)
def test_connect_failure_is_not_accepted_but_read_loss_is_indeterminate(
    error_type: type[httpx.RequestError],
    expected: DeliveryOutcome,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise error_type("synthetic-private-diagnostic", request=request)

    receipt = transport(transport=httpx.MockTransport(handle)).send(REQUEST)
    assert receipt.outcome == expected and "private" not in repr(receipt)


def test_pre_dispatch_cancellation_contacts_no_provider() -> None:
    receipt = transport().send(REQUEST, cancelled=lambda: True)
    assert receipt.outcome == DeliveryOutcome.NOT_ACCEPTED and receipt.code == "MAIL_CANCELLED"


def test_timeout_and_cancellation_stop_local_pending_io_without_claiming_remote_rejection() -> None:
    interrupted = 0

    async def handle(_: httpx.Request) -> httpx.Response:
        nonlocal interrupted
        try:
            await asyncio.sleep(60)
        finally:
            interrupted += 1
        return response(MailProfile.RESEND)

    adapter = transport(transport=httpx.MockTransport(handle))
    receipt = adapter.send(REQUEST)
    assert receipt.outcome == DeliveryOutcome.INDETERMINATE and receipt.code == "MAIL_TIMEOUT"
    checks = 0

    def cancel() -> bool:
        nonlocal checks
        checks += 1
        return checks > 1

    receipt = adapter.send(REQUEST, cancelled=cancel)
    assert receipt.outcome == DeliveryOutcome.INDETERMINATE and receipt.code == "MAIL_CANCELLED"
    assert interrupted == 2
