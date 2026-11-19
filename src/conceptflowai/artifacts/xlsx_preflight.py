"""Bound OOXML ZIP/XML input before openpyxl interprets workbook content."""

from __future__ import annotations

import io
import posixpath
import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import iterparse

from conceptflowai.artifacts.scan import ScanRejected
from conceptflowai.artifacts.xlsx import XlsxLimits

MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
MAIN_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_COORDINATE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
_BLOCKED_PARTS = (
    "vbaproject",
    "activex",
    "embeddings/",
    "externallinks/",
    "connections",
    "querytables/",
    "customui/",
    "macrosheets/",
    "dialogsheets/",
    "webextensions/",
)
_BLOCKED_TYPES = (
    "macroenabled",
    "macrosheet",
    "dialogsheet",
    "vba",
    "oleobject",
    "activex",
    "externalLink",
    "connections",
    "querytable",
)


@dataclass(frozen=True)
class SheetPart:
    name: str
    path: str
    visible: bool


class Archive:
    def __init__(self, data: bytes, limits: XlsxLimits) -> None:
        self.limits = limits
        self.xml_parts: set[str] = set()
        self.shared_string_parts: set[str] = set()
        self.shared_string_count = 0
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
        except (OSError, zipfile.BadZipFile):
            raise ScanRejected("XLSX_ARCHIVE_INVALID") from None
        try:
            self._validate()
            self.sheets = self._sheets()
        except BaseException:
            self.zip.close()
            raise

    def close(self) -> None:
        self.zip.close()

    def read(self, name: str) -> bytes:
        try:
            info = self.zip.getinfo(name)
            with self.zip.open(info) as source:
                content = source.read(self.limits.max_member_bytes + 1)
            if len(content) > self.limits.max_member_bytes or len(content) != info.file_size:
                raise ScanRejected("XLSX_ARCHIVE_LIMIT_EXCEEDED")
            return content
        except (KeyError, OSError, RuntimeError, zipfile.BadZipFile, EOFError):
            raise ScanRejected("XLSX_ARCHIVE_INVALID") from None

    def xml(self, name: str) -> Element:
        root: Element | None = None
        try:
            depth = nodes = strings = styles = 0
            for event, element in iterparse(
                io.BytesIO(self.read(name)),
                events=("start", "end"),
                forbid_dtd=True,
                forbid_entities=True,
                forbid_external=True,
            ):
                if event == "start":
                    if root is None:
                        root = element
                    depth += 1
                    nodes += 1
                    if depth > self.limits.max_xml_depth or nodes > self.limits.max_xml_nodes:
                        raise ScanRejected("XLSX_XML_LIMIT_EXCEEDED")
                    tag = local(element.tag)
                    strings += tag == "si"
                    styles += tag == "xf"
                    if strings > self.limits.max_shared_strings or styles > self.limits.max_styles:
                        raise ScanRejected("XLSX_XML_LIMIT_EXCEEDED")
                    if any(len(value) > 65536 for value in element.attrib.values()):
                        raise ScanRejected("XLSX_XML_LIMIT_EXCEEDED")
                else:
                    if element.text is not None and len(element.text) > 1_048_576:
                        raise ScanRejected("XLSX_XML_LIMIT_EXCEEDED")
                    depth -= 1
        except (DefusedXmlException, SyntaxError, ValueError):
            raise ScanRejected("XLSX_XML_INVALID") from None
        if root is None:
            raise ScanRejected("XLSX_XML_INVALID")
        return root

    def _validate(self) -> None:
        members = self.zip.infolist()
        if not members or len(members) > self.limits.max_members:
            raise ScanRejected("XLSX_ARCHIVE_LIMIT_EXCEEDED")
        seen: set[str] = set()
        total = 0
        for info in members:
            name = info.filename
            normalized = unicodedata.normalize("NFC", name).casefold()
            if (
                not name
                or len(name) > 512
                or info.orig_filename != name
                or any(ord(char) < 32 or ord(char) == 127 for char in name)
                or "\\" in name
                or "%" in name
                or "\x00" in name
                or name.startswith("/")
                or name.endswith("//")
                or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
                or normalized in seen
                or stat.S_ISLNK(info.external_attr >> 16)
            ):
                raise ScanRejected("XLSX_ARCHIVE_INVALID")
            seen.add(normalized)
            if info.flag_bits & 1 or info.compress_type not in {
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            }:
                raise ScanRejected("XLSX_ARCHIVE_INVALID")
            total += info.file_size
            if (
                info.file_size > self.limits.max_member_bytes
                or total > self.limits.max_expanded_bytes
                or info.file_size > max(1, info.compress_size) * self.limits.max_compression_ratio
                or (
                    normalized == "xl/sharedstrings.xml"
                    and info.file_size > self.limits.max_shared_strings_bytes
                )
            ):
                raise ScanRejected("XLSX_ARCHIVE_LIMIT_EXCEEDED")
            if any(part in normalized for part in _BLOCKED_PARTS):
                raise ScanRejected("XLSX_ACTIVE_CONTENT_UNSUPPORTED")
            # Reading every member checks the actual expansion length and CRC,
            # including inert images that openpyxl might otherwise ignore.
            self.read(name)
            if normalized.endswith((".xml", ".rels")):
                root = self.xml(name)
                if normalized.endswith(".rels"):
                    self._relationships(name, root)
                if normalized == "[content_types].xml":
                    self._content_types(root)
        required = {
            "[Content_Types].xml",
            "_rels/.rels",
            "xl/workbook.xml",
            "xl/_rels/workbook.xml.rels",
        }
        if not required.issubset(self.zip.namelist()):
            raise ScanRejected("XLSX_ARCHIVE_INVALID")
        if len(self.shared_string_parts) > 1:
            raise ScanRejected("XLSX_SHARED_STRINGS_INVALID")
        for name in self.xml_parts:
            if name not in self.zip.namelist():
                raise ScanRejected("XLSX_ARCHIVE_INVALID")
            if (
                name in self.shared_string_parts
                and self.zip.getinfo(name).file_size > self.limits.max_shared_strings_bytes
            ):
                raise ScanRejected("XLSX_ARCHIVE_LIMIT_EXCEEDED")
            if name in self.shared_string_parts:
                root = self.xml(name)
                strings = root.findall(f"{{{MAIN_NS}}}si")
                if (
                    root.tag != f"{{{MAIN_NS}}}sst"
                    or list(root.iter(f"{{{MAIN_NS}}}si")) != strings
                ):
                    raise ScanRejected("XLSX_SHARED_STRINGS_INVALID")
                self.shared_string_count = len(strings)
            elif not name.casefold().endswith((".xml", ".rels")):
                self.xml(name)

    def _content_types(self, root: Element) -> None:
        if root.tag != f"{{{CONTENT_NS}}}Types":
            raise ScanRejected("XLSX_CONTENT_TYPE_UNSUPPORTED")
        workbook = False
        parts: set[str] = set()
        default_extensions: set[str] = set()
        for child in root:
            value = child.get("ContentType", "")
            if any(word.casefold() in value.casefold() for word in _BLOCKED_TYPES):
                raise ScanRejected("XLSX_ACTIVE_CONTENT_UNSUPPORTED")
            part = child.get("PartName")
            if part is None:
                extension = child.get("Extension", "")
                if not extension or extension.casefold() in default_extensions:
                    raise ScanRejected("XLSX_ARCHIVE_INVALID")
                default_extensions.add(extension.casefold())
                if value.endswith("+xml") or value in {"application/xml", "text/xml"}:
                    self.xml_parts.update(
                        name
                        for name in self.zip.namelist()
                        if name.rsplit(".", 1)[-1].casefold() == extension.casefold()
                    )
            else:
                if not part.startswith("/") or part[1:] not in self.zip.namelist():
                    raise ScanRejected("XLSX_ARCHIVE_INVALID")
                if value.endswith("+xml") or value in {"application/xml", "text/xml"}:
                    self.xml_parts.add(part[1:])
                if value.endswith(".sharedStrings+xml"):
                    self.shared_string_parts.add(part[1:])
                if "spreadsheetml.template.main+xml" in value:
                    raise ScanRejected("XLSX_CONTENT_TYPE_UNSUPPORTED")
                if value == MAIN_TYPE and part != "/xl/workbook.xml":
                    raise ScanRejected("XLSX_CONTENT_TYPE_UNSUPPORTED")
                if part in parts:
                    raise ScanRejected("XLSX_ARCHIVE_INVALID")
                parts.add(part)
                if part == "/xl/workbook.xml":
                    workbook = value == MAIN_TYPE
        if not workbook:
            raise ScanRejected("XLSX_CONTENT_TYPE_UNSUPPORTED")

    def _relationships(self, name: str, root: Element) -> None:
        if root.tag != f"{{{REL_NS}}}Relationships":
            raise ScanRejected("XLSX_RELATIONSHIP_INVALID")
        ids: set[str] = set()
        for relation in root:
            if relation.tag != f"{{{REL_NS}}}Relationship":
                raise ScanRejected("XLSX_RELATIONSHIP_INVALID")
            identifier = relation.get("Id", "")
            kind = relation.get("Type", "")
            target = relation.get("Target", "")
            if not identifier or identifier in ids or not target or len(target) > 2048:
                raise ScanRejected("XLSX_RELATIONSHIP_INVALID")
            ids.add(identifier)
            if any(word.casefold() in kind.casefold() for word in _BLOCKED_TYPES):
                raise ScanRejected("XLSX_ACTIVE_CONTENT_UNSUPPORTED")
            mode = relation.get("TargetMode", "Internal")
            if mode.casefold() == "external":
                # Hyperlinks are inert metadata; no library fetch is permitted.
                if kind != DOC_REL + "hyperlink":
                    raise ScanRejected("XLSX_EXTERNAL_DATA_UNSUPPORTED")
                continue
            if mode != "Internal" or urlsplit(target).scheme or "\\" in target or "%" in target:
                raise ScanRejected("XLSX_RELATIONSHIP_INVALID")
            resolved = resolve_target(name, target)
            if resolved not in self.zip.namelist():
                raise ScanRejected("XLSX_RELATIONSHIP_INVALID")

    def _sheets(self) -> tuple[SheetPart, ...]:
        root = self.xml("xl/workbook.xml")
        if root.tag != f"{{{MAIN_NS}}}workbook":
            raise ScanRejected("XLSX_WORKBOOK_INVALID")
        relations = self.xml("xl/_rels/workbook.xml.rels")
        targets = {
            item.get("Id"): resolve_target("xl/_rels/workbook.xml.rels", item.get("Target", ""))
            for item in relations
            if item.get("Type") == DOC_REL + "worksheet"
        }
        result: list[SheetPart] = []
        names: set[str] = set()
        sheets = root.find(f"{{{MAIN_NS}}}sheets")
        if sheets is None:
            raise ScanRejected("XLSX_WORKBOOK_INVALID")
        for sheet in sheets:
            name = sheet.get("name", "")
            path = targets.get(sheet.get(f"{{{DOC_REL[:-1]}}}id"))
            if not name or len(name) > 31 or name.casefold() in names or path is None:
                raise ScanRejected("XLSX_WORKBOOK_INVALID")
            names.add(name.casefold())
            result.append(SheetPart(name, path, sheet.get("state", "visible") == "visible"))
        if not result or len(result) > self.limits.max_sheets:
            raise ScanRejected("XLSX_SHEET_LIMIT_EXCEEDED")
        return tuple(result)


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def resolve_target(relation_name: str, target: str) -> str:
    if relation_name == "_rels/.rels":
        base = ""
    else:
        base = posixpath.dirname(posixpath.dirname(relation_name))
    resolved = posixpath.normpath(
        target.lstrip("/") if target.startswith("/") else posixpath.join(base, target)
    )
    if resolved == ".." or resolved.startswith("../") or resolved.startswith("/"):
        raise ScanRejected("XLSX_RELATIONSHIP_INVALID")
    return resolved


def coordinate(value: str) -> tuple[int, int]:
    match = _COORDINATE.fullmatch(value)
    if match is None:
        raise ScanRejected("XLSX_CELL_COORDINATE_INVALID")
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - 64
    return int(match[2]), column


def plain_range(value: str) -> dict[str, int]:
    parts = value.split(":")
    if len(parts) not in {1, 2}:
        raise ScanRejected("XLSX_MERGED_RANGE_INVALID")
    first = coordinate(parts[0])
    last = coordinate(parts[-1])
    if first[0] > last[0] or first[1] > last[1]:
        raise ScanRejected("XLSX_MERGED_RANGE_INVALID")
    return {"min_row": first[0], "max_row": last[0], "min_column": first[1], "max_column": last[1]}
