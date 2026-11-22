"""Nonexecuting source checks and bounded strict JSON."""

from pathlib import Path
from typing import Any

import pytest

from conceptflowai.sandbox import SandboxError, source_hash, source_issues
from conceptflowai.sandbox.contract import MAX_SOURCE_BYTES, decode_json, encode_json, timeout_value


@pytest.mark.parametrize(
    "source",
    [
        "def main(inputs):\n return inputs",
        "import os, socket, subprocess\ndef main(inputs):\n return inputs",
        "def helper(): pass\ndef main(inputs: dict) -> dict:\n return inputs",
        "def main(inputs, /): return inputs",
        "def main(**fields): return fields",
    ],
)
def test_source_accepts_general_imports_without_host_execution(source: str) -> None:
    assert source_issues(source) == ()


@pytest.mark.parametrize(
    "source",
    [
        "",
        "def main(: secret-value",
        "def main(x, x): pass",
        "return 1\ndef main(inputs): return inputs",
        "def main(inputs): nonlocal missing",
        "def other(inputs): pass",
        "async def main(inputs): pass",
        "def main(): pass",
        "def main(inputs, *args): pass",
        "def main(inputs):pass\ndef main(inputs): pass",
        "\x00",
    ],
)
def test_bad_source_reports_fixed_messages_and_locations(source: str) -> None:
    issues = source_issues(source)
    assert issues
    assert set(issues[0]) == {"code", "path", "message", "line", "column"}
    assert issues[0]["path"] == "/source"
    assert "secret-value" not in str(issues)


def test_source_review_never_executes_top_level_code(tmp_path: Path) -> None:
    target = tmp_path / "must-not-exist"
    source = f"open({str(target)!r}, 'w').write('private')\ndef main(inputs): return inputs"
    assert source_issues(source) == ()
    assert not target.exists()


def test_source_bound_is_utf8_bytes_and_hash_preserves_whitespace() -> None:
    source = "def main(inputs): return inputs\n#"
    assert source_issues(source + "a" * (MAX_SOURCE_BYTES - len(source))) == ()
    assert source_issues(source + "a" * MAX_SOURCE_BYTES)
    assert source_hash(source) != source_hash(source + " ")
    assert len(source_hash(source)) == 64


@pytest.mark.parametrize(
    "data",
    [
        b'{"x":1,"x":2}',
        b"NaN",
        b"Infinity",
        b'{"x":-Infinity}',
        b'"\xff"',
        b"[] trailing",
        b"[" * 40 + b"0" + b"]" * 40,
    ],
)
def test_strict_json_rejects_ambiguous_or_unbounded_input(data: bytes) -> None:
    with pytest.raises(SandboxError, match="bounded JSON"):
        decode_json(data, 1000, "SANDBOX_INPUT_INVALID")


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        {1: "secret"},
        object(),
        2**5000,
        [[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[0]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]],
    ],
)
def test_json_output_rejects_non_json_values(value: Any) -> None:
    with pytest.raises(SandboxError):
        encode_json(value, 1000, "SANDBOX_OUTPUT_INVALID")


@pytest.mark.parametrize("value", [0, -1, 31, True, float("nan"), float("inf"), 10**1500, "1"])
def test_timeout_cannot_raise_or_escape_policy(value: Any) -> None:
    with pytest.raises(SandboxError) as failure:
        timeout_value(value)
    assert failure.value.code == "SANDBOX_REQUEST_INVALID"


def test_json_roundtrip_and_safe_errors() -> None:
    value = {"x": [None, True, -2, 0.5, "é\n"]}
    assert (
        decode_json(
            encode_json(value, 1000, "SANDBOX_INPUT_INVALID"), 1000, "SANDBOX_INPUT_INVALID"
        )
        == value
    )
    assert "private" not in str(SandboxError("private"))


@pytest.mark.parametrize("value", [9007199254740992, -9007199254740992])
def test_json_transport_rejects_integers_that_browser_would_round(value: int) -> None:
    from conceptflowai.sandbox import SandboxError
    from conceptflowai.sandbox.contract import encode_json

    with pytest.raises(SandboxError):
        encode_json({"value": value}, 1024, "SANDBOX_INPUT_INVALID")


@pytest.mark.parametrize(
    "signature,valid",
    [
        ("name, count=1", True),
        ("*, name, count=1", True),
        ("**fields", True),
        ("name, count", False),
        ("name", False),
        ("name, /", False),
    ],
)
def test_keyword_signature_matches_required_and_optional_fields(
    signature: str, valid: bool
) -> None:
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "count": {"type": "integer"}},
        "required": ["name"],
    }
    assert (not source_issues(f"def main({signature}): pass", schema)) == valid
