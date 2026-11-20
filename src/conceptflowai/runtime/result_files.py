"""Downloads derived from the authenticated run's saved result."""

import base64
import io
import json
import re
from typing import Any, Literal

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

DownloadFormat = Literal["json", "pdf", "file"]


class ResultFileError(ValueError):
    """The result cannot be represented in the requested download format."""


def _pdf(value: Any) -> bytes:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True, pageCompression=1)
    canvas.setTitle("Workflow result")
    # Courier has fixed character widths. Escape unsupported glyphs and controls
    # instead of rendering missing characters or interpreting document markup.
    y = 0
    pages = 0
    for paragraph in text.replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).split("\n"):
        printable = "".join(c if c.isprintable() else ascii(c)[1:-1] for c in paragraph)
        line = printable.encode("cp1252", "backslashreplace").decode("cp1252")
        for offset in range(0, max(1, len(line)), 88):
            if y < 45:
                if pages == 200:
                    raise ResultFileError("PDF_RESULT_TOO_LONG")
                if pages:
                    canvas.showPage()
                canvas.setFont("Courier", 9)
                y = 790
                pages += 1
            canvas.drawString(44, y, line[offset : offset + 88])
            y -= 13
    canvas.save()
    return buffer.getvalue()


def result_file(value: Any, format: DownloadFormat) -> tuple[str, str, bytes]:
    if format == "json":
        return (
            "result.json",
            "application/json",
            json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"),
        )
    if format == "pdf":
        return "result.pdf", "application/pdf", _pdf(value)

    if not isinstance(value, dict):
        raise ResultFileError("RESULT_FILE_INVALID")
    filename = value.get("filename")
    if (
        not isinstance(filename, str)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._ -]{0,119}", filename)
        or filename.endswith((" ", "."))
    ):
        raise ResultFileError("RESULT_FILE_INVALID")
    if set(value) == {"filename", "content"} and isinstance(value["content"], str):
        data = value["content"].encode("utf-8")
    elif set(value) == {"filename", "content_base64"} and isinstance(value["content_base64"], str):
        try:
            data = base64.b64decode(value["content_base64"], validate=True)
        except ValueError:
            raise ResultFileError("RESULT_FILE_INVALID") from None
    else:
        raise ResultFileError("RESULT_FILE_INVALID")
    return filename, "application/octet-stream", data
