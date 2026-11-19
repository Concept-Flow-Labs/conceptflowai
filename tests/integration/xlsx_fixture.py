"""Synthetic worksheet source with exact stored numeric XML values."""

import io
import zipfile
from typing import Any
from xml.etree import ElementTree

from openpyxl import Workbook

SHEET = "销售 Sales"


def workbook_bytes() -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = SHEET
    sheet.merge_cells("A1:C1")
    sheet["A1"] = "Synthetic quarterly sales"
    rows: list[list[Any]] = [
        ["region", "product", "revenue"],
        ["North", "A", 0.1],
        ["North", "B", 0.2],
        ["South", "C", -0.1],
        ["West", "Huge", 9007199254740992],
        ["West", "Small", 0.09],
    ]
    for row in rows:
        sheet.append(row)
    lookup = book.create_sheet("Lookup")
    lookup.append(["code", "label"])
    lookup.append(["A", "Synthetic"])
    output = io.BytesIO()
    book.save(output)
    # The fixture writes the intended stored values directly; an Excel writer's
    # float conversion must not pre-round the independent test input.
    raw_values = {
        "C3": "0.10",
        "C4": "0.20",
        "C5": "-0.10",
        "C6": "9007199254740993.01",
        "C7": "0.09",
    }
    rewritten = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(output.getvalue())) as source,
        zipfile.ZipFile(
            rewritten,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as target,
    ):
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                tree = ElementTree.fromstring(data)
                namespace = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                for cell in tree.findall(".//s:c", namespace):
                    if cell.get("r") in raw_values:
                        value = cell.find("s:v", namespace)
                        assert value is not None
                        value.text = raw_values[cell.attrib["r"]]
                data = ElementTree.tostring(tree, encoding="utf-8")
            target.writestr(info, data)
    return rewritten.getvalue()
