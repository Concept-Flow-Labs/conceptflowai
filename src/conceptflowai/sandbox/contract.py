"""Closed bounded JSON protocol and nonexecuting Python source checks."""

from __future__ import annotations

import ast
import hashlib
import json
import math
from typing import Any

from conceptflowai.sandbox.errors import SandboxError

MAX_SOURCE_BYTES = 65_536
MAX_INPUT_BYTES = 262_144
MAX_OUTPUT_BYTES = 262_144
MAX_FRAME_BYTES = 1_048_576
MAX_SECONDS = 30.0


def _json_value(value: Any, depth: int = 0, budget: list[int] | None = None) -> None:
    remaining = budget if budget is not None else [10_000]
    remaining[0] -= 1
    if depth > 32 or remaining[0] < 0:
        raise ValueError
    if value is None or type(value) is bool:
        return
    if type(value) is int and abs(value) <= 9_007_199_254_740_991:
        return
    if type(value) is float and math.isfinite(value):
        return
    if isinstance(value, str):
        value.encode("utf-8")
        return
    if type(value) is list:
        for item in value:
            _json_value(item, depth + 1, remaining)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for key, item in value.items():
            key.encode("utf-8")
            _json_value(item, depth + 1, remaining)
        return
    raise ValueError


def encode_json(value: Any, maximum: int, code: str) -> bytes:
    try:
        _json_value(value)
        result = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        if len(result) > maximum:
            raise ValueError
        return result
    except (ValueError, TypeError, RecursionError, OverflowError, UnicodeError):
        raise SandboxError(code) from None


def decode_json(data: bytes, maximum: int, code: str) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError

    try:
        if len(data) > maximum:
            raise ValueError
        result = json.loads(
            data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_constant
        )
        _json_value(result)
        return result
    except (ValueError, TypeError, RecursionError, OverflowError, UnicodeError):
        raise SandboxError(code) from None


def source_hash(source: str) -> str:
    if not isinstance(source, str):
        raise SandboxError("SANDBOX_SOURCE_INVALID")
    try:
        return hashlib.sha256(source.encode("utf-8")).hexdigest()
    except UnicodeError:
        raise SandboxError("SANDBOX_SOURCE_INVALID") from None


def source_issues(source: str) -> tuple[dict[str, Any], ...]:
    def issue(
        code: str, message: str, line: int = 1, column: int = 1
    ) -> tuple[dict[str, Any], ...]:
        return (
            {"code": code, "path": "/source", "message": message, "line": line, "column": column},
        )

    try:
        if not isinstance(source, str) or not 0 < len(source.encode("utf-8")) <= MAX_SOURCE_BYTES:
            raise ValueError
        tree = ast.parse(source)
    except SyntaxError as error:
        return issue(
            "PYTHON_SYNTAX_INVALID",
            "The Python source has invalid syntax.",
            error.lineno or 1,
            error.offset or 1,
        )
    except (ValueError, TypeError, RecursionError, UnicodeError, MemoryError):
        return issue("PYTHON_SOURCE_INVALID", "Provide bounded UTF-8 Python source.")
    functions = [
        item
        for item in tree.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "main"
    ]
    if len(functions) != 1 or not isinstance(functions[0], ast.FunctionDef):
        return issue(
            "PYTHON_SIGNATURE_INVALID", "Define exactly one synchronous main(inputs) function."
        )
    function = functions[0]
    args = function.args
    positional = args.posonlyargs + args.args
    if (
        len(positional) != 1
        or positional[0].arg != "inputs"
        or args.defaults
        or args.kwonlyargs
        or args.vararg
        or args.kwarg
    ):
        return issue(
            "PYTHON_SIGNATURE_INVALID",
            "Define main(inputs) with one required positional argument.",
            function.lineno,
            function.col_offset + 1,
        )
    return ()


def timeout_value(value: Any) -> float:
    if type(value) not in (int, float) or not 0 < value <= MAX_SECONDS or not math.isfinite(value):
        raise SandboxError("SANDBOX_REQUEST_INVALID")
    return float(value)
