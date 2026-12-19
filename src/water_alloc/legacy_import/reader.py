"""Byte-faithful CSV reading.

* Decoding is explicit: ``auto`` accepts a UTF-8 BOM or strict UTF-8 only.
  Windows-1252 must be declared. Undecodable bytes are a hard failure, never a
  silent replacement.
* Lines are split on ``\\n`` only, so embedded ``\\r\\n`` or ``\\n`` inside quoted
  evidence fields reach the CSV parser unchanged.
* Every record carries its byte range in the original file and a digest of
  those exact bytes. A re-encoding check proves the offsets are faithful.
* A malformed record does not abort the file: its physical lines become a
  quarantined raw fragment and parsing resumes on the next line.
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass, field

from water_alloc.canonical import sha256_bytes

BOM = b"\xef\xbb\xbf"
ENCODINGS = ("auto", "utf-8", "utf-8-sig", "cp1252")
_ALIASES = {"windows-1252": "cp1252", "utf8": "utf-8", "utf-8-bom": "utf-8-sig"}


class EncodingRejectedError(ValueError):
    """The file cannot be decoded faithfully with the declared encoding."""


@dataclass(frozen=True)
class FileNote:
    """A file-level observation produced while decoding."""

    code: str
    detail: str


@dataclass(frozen=True)
class RawRecord:
    index: int  # 0 is the header record
    cells: list[str] | None  # None for a malformed fragment
    text: str  # exact decoded text, including line terminators
    byte_start: int
    byte_end: int
    line_start: int  # 1-based physical line numbers
    line_end: int
    record_sha256: str
    error: str | None = None


@dataclass(frozen=True)
class DecodedFile:
    sha256: str
    size: int
    encoding_declared: str
    encoding_used: str
    bom: bool
    line_endings: dict[str, int]
    records: list[RawRecord]
    notes: list[FileNote] = field(default_factory=list[FileNote])


def normalize_encoding_name(name: str) -> str:
    lowered = name.strip().lower()
    lowered = _ALIASES.get(lowered, lowered)
    if lowered not in ENCODINGS:
        options = ", ".join(ENCODINGS)
        raise EncodingRejectedError(f"unsupported encoding {name!r}; use one of {options}")
    return lowered


def _decode(data: bytes, declared: str) -> tuple[str, str, bool, list[FileNote]]:
    """Return (text, codec, bom_present, notes)."""
    notes: list[FileNote] = []
    bom = data.startswith(BOM)
    if declared == "cp1252":
        if bom:
            raise EncodingRejectedError(
                "file starts with a UTF-8 BOM but Windows-1252 was declared; "
                "decoding would corrupt the header"
            )
        try:
            text = data.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise EncodingRejectedError(
                f"byte 0x{data[exc.start]:02x} at offset {exc.start} is undefined in Windows-1252"
            ) from exc
        if not data.isascii():
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                pass
            else:
                notes.append(
                    FileNote(
                        "declared_cp1252_but_valid_utf8",
                        "non-ASCII bytes also decode as UTF-8; confirm the declared "
                        "encoding to avoid mojibake",
                    )
                )
        return text, "cp1252", False, notes

    body = data[len(BOM) :] if bom else data
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        offset = exc.start + (len(BOM) if bom else 0)
        raise EncodingRejectedError(
            f"invalid UTF-8 at byte offset {offset}; if this is a Windows-1252 export, "
            "declare the encoding explicitly (cp1252). No fallback is attempted."
        ) from exc
    if bom:
        notes.append(FileNote("bom_present", "UTF-8 byte order mark detected and preserved"))
    return text, "utf-8", bom, notes


def _physical_lines(text: str) -> list[str]:
    """Split on LF only, keeping terminators. CR and other separators stay inside lines."""
    lines: list[str] = []
    start = 0
    while start < len(text):
        end = text.find("\n", start)
        if end == -1:
            lines.append(text[start:])
            break
        lines.append(text[start : end + 1])
        start = end + 1
    return lines


def _line_ending_counts(lines: list[str]) -> dict[str, int]:
    counts = {"crlf": 0, "lf": 0, "cr_only": 0, "unterminated_last_line": 0}
    for line in lines:
        if line.endswith("\r\n"):
            counts["crlf"] += 1
            counts["cr_only"] += line[:-2].count("\r")
        elif line.endswith("\n"):
            counts["lf"] += 1
            counts["cr_only"] += line[:-1].count("\r")
        else:
            counts["unterminated_last_line"] += 1
            counts["cr_only"] += line.count("\r")
    return counts


def read_csv_bytes(data: bytes, encoding: str = "auto") -> DecodedFile:
    declared = normalize_encoding_name(encoding)
    text, codec, bom, notes = _decode(data, declared)
    lines = _physical_lines(text)

    # Byte offset of every physical line, proven by re-encoding.
    offsets: list[int] = []
    position = len(BOM) if bom else 0
    for line in lines:
        offsets.append(position)
        position += len(line.encode(codec))
    offsets.append(position)
    if position != len(data):
        raise EncodingRejectedError("decoded text does not re-encode to the original byte length")

    records: list[RawRecord] = []
    cursor = 0

    def feed(start: int, consumed: list[int]) -> Iterator[str]:
        for i in range(start, len(lines)):
            consumed[0] += 1
            yield lines[i]

    while cursor < len(lines):
        consumed = [0]
        reader = csv.reader(feed(cursor, consumed), strict=True)
        cells: list[str] | None
        error: str | None = None
        try:
            cells = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            cells = None
            error = str(exc)
        count = max(consumed[0], 1)
        end = cursor + count
        record_text = "".join(lines[cursor:end])
        raw = data[offsets[cursor] : offsets[end]]
        if raw != record_text.encode(codec):
            raise EncodingRejectedError(f"byte range mismatch at physical line {cursor + 1}")
        records.append(
            RawRecord(
                index=len(records),
                cells=cells,
                text=record_text,
                byte_start=offsets[cursor],
                byte_end=offsets[end],
                line_start=cursor + 1,
                line_end=end,
                record_sha256=sha256_bytes(raw),
                error=error,
            )
        )
        cursor = end

    endings = _line_ending_counts(lines)
    styles = [name for name in ("crlf", "lf") if endings[name]]
    if len(styles) > 1 or endings["cr_only"]:
        notes.append(FileNote("line_endings_mixed", f"physical line endings: {endings}"))
    return DecodedFile(
        sha256=sha256_bytes(data),
        size=len(data),
        encoding_declared=declared,
        encoding_used="utf-8-sig" if bom else codec,
        bom=bom,
        line_endings=endings,
        records=records,
        notes=notes,
    )
