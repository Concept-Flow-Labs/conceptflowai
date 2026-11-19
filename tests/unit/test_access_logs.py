import logging

from conceptflowai.observability.access import AccessQueryRedaction


def test_callback_codes_are_not_logged() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "server.py",
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "127.0.0.1",
            "GET",
            "/api/v1/auth/callback?code=private-code&state=private-state",
            "1.1",
            303,
        ),
        None,
    )
    assert AccessQueryRedaction().filter(record)
    assert "/api/v1/auth/callback" in record.getMessage()
    assert "private-" not in record.getMessage()


def test_unknown_access_log_format_fails_closed() -> None:
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, "secret", (), None)
    assert not AccessQueryRedaction().filter(record)
