import csv
import hashlib
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from conceptflowai.artifacts.scan import ScanRejected, ScanResult, scan_csv
from conceptflowai.artifacts.service import UploadRequest


def scan(data: bytes, **options: int) -> ScanResult:
    return scan_csv(
        data, expected_size=len(data), expected_sha256=hashlib.sha256(data).hexdigest(), **options
    )


def test_unicode_and_decimal_text_are_preserved_without_interpretation() -> None:
    result = scan("region,revenue\n北,0.10\nSüd,-3.20\n".encode())
    assert result.preview["rows"] == [["北", "0.10"], ["Süd", "-3.20"]]
    assert result.preview["row_count"] == 2
    assert result.policy == "csv-structural-v1"


@pytest.mark.parametrize(
    "data,code",
    [
        (b"", "CSV_EMPTY"),
        (b" \n", "CSV_EMPTY"),
        (b"a,a\n1,2", "CSV_HEADER_INVALID"),
        (b"a,\n1,2", "CSV_HEADER_INVALID"),
        (b"a,b\n1", "CSV_ROW_WIDTH_INVALID"),
        (b'a\n"unclosed', "CSV_MALFORMED"),
        (b"a\n\xff", "CSV_ENCODING_INVALID"),
        (b"a\n\x00", "FILE_CONTENT_UNSUPPORTED"),
        (b"<html>unsafe</html>", "FILE_CONTENT_UNSUPPORTED"),
        (b"%PDF-1.7", "FILE_CONTENT_UNSUPPORTED"),
        (b"PK\x03\x04", "FILE_CONTENT_UNSUPPORTED"),
    ],
)
def test_bad_or_disguised_input_is_rejected(data: bytes, code: str) -> None:
    with pytest.raises(ScanRejected) as error:
        scan(data)
    assert error.value.code == code


def test_size_and_digest_must_match_exactly() -> None:
    data = b"a\n1\n"
    for size, digest, code in (
        (len(data) + 1, hashlib.sha256(data).hexdigest(), "UPLOAD_SIZE_MISMATCH"),
        (len(data), "0" * 64, "UPLOAD_CHECKSUM_MISMATCH"),
    ):
        with pytest.raises(ScanRejected) as error:
            scan_csv(data, expected_size=size, expected_sha256=digest)
        assert error.value.code == code


@pytest.mark.parametrize(
    "option,value,data,code",
    [
        ("max_bytes", 2, b"a\n1", "FILE_TOO_LARGE"),
        ("max_rows", 1, b"a\n1\n2", "CSV_ROW_LIMIT_EXCEEDED"),
        ("max_columns", 1, b"a,b\n1,2", "CSV_COLUMN_LIMIT_EXCEEDED"),
        ("max_field_characters", 3, b"a\nlong", "CSV_MALFORMED"),
    ],
)
def test_resource_limits(option: str, value: int, data: bytes, code: str) -> None:
    previous = csv.field_size_limit()
    with pytest.raises(ScanRejected) as error:
        scan(data, **{option: value})
    assert error.value.code == code
    assert csv.field_size_limit() == previous


def test_preview_is_bounded_and_later_invalid_rows_still_fail() -> None:
    result = scan(b"a\n1\n2\n3", preview_rows=1)
    assert result.preview == {"columns": ["a"], "rows": [["1"]], "row_count": 3, "truncated": True}
    with pytest.raises(ScanRejected):
        scan(b"a\n1\n2,3", preview_rows=1)
    result = scan(("a\n" + "x" * 1000 + "\nsmall\n").encode(), preview_max_bytes=256)
    assert result.preview["rows"] == []  # A contiguous prefix, not silently skipped rows.
    assert len(json.dumps(result.preview).encode()) <= 256


def test_header_reserves_room_for_final_row_count() -> None:
    data = (("a" * 957) + "\n" + "v\n" * 10_000).encode()
    with pytest.raises(ScanRejected) as error:
        scan(data, preview_max_bytes=1024)
    assert error.value.code == "CSV_HEADER_TOO_LARGE"


def test_formulas_and_html_are_inert_json_data_and_header_only_is_valid_csv() -> None:
    result = scan(b'a\n"=SUM(1,2)"\n<script>alert(1)</script>\n')
    assert result.preview["rows"][0][0] == "=SUM(1,2)"
    assert scan(b"a,b\n").preview["row_count"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"file_name": "../sales.csv"},
        {"file_name": "sales.csv\r\nX: bad"},
        {"file_name": "file.html"},
        {"media_type": "text/html"},
        {"size_bytes": True},
        {"size_bytes": "10"},
        {"sha256": "bad"},
        {"unexpected": "field"},
    ],
)
def test_upload_metadata_is_strict(changes: dict[str, object]) -> None:
    payload = {
        "workspace_id": str(uuid4()),
        "file_name": "sales.csv",
        "media_type": "text/csv",
        "size_bytes": 10,
        "sha256": "a" * 64,
        **changes,
    }
    with pytest.raises(ValidationError):
        UploadRequest.model_validate_json(json.dumps(payload))
