"""Encoding, line endings, byte offsets and malformed-record recovery."""

from __future__ import annotations

import pytest

from water_alloc.legacy_import.reader import EncodingRejectedError, read_csv_bytes


def test_utf8_without_bom() -> None:
    decoded = read_csv_bytes("a,b\r\n1,é\r\n".encode())
    assert decoded.encoding_used == "utf-8"
    assert not decoded.bom
    assert decoded.records[1].cells == ["1", "é"]


def test_utf8_bom_is_detected_and_offsets_account_for_it() -> None:
    data = b"\xef\xbb\xbfa,b\r\n1,\xc3\xa9\r\n"
    decoded = read_csv_bytes(data)
    assert decoded.encoding_used == "utf-8-sig"
    assert decoded.records[0].cells == ["a", "b"]  # BOM is not part of the header
    assert decoded.records[0].byte_start == 3
    second = decoded.records[1]
    assert data[second.byte_start : second.byte_end] == b"1,\xc3\xa9\r\n"
    assert "bom_present" in {n.code for n in decoded.notes}


def test_windows_1252_requires_explicit_declaration() -> None:
    data = "a,b\r\n1,Júcar – 7.000 m³\r\n".encode("cp1252")
    with pytest.raises(EncodingRejectedError, match="declare the encoding explicitly"):
        read_csv_bytes(data)
    decoded = read_csv_bytes(data, "cp1252")
    assert decoded.records[1].cells == ["1", "Júcar – 7.000 m³"]
    assert decoded.encoding_used == "cp1252"


def test_windows_1252_undefined_byte_is_rejected() -> None:
    with pytest.raises(EncodingRejectedError, match="undefined in Windows-1252"):
        read_csv_bytes(b"a\r\n\x81\r\n", "cp1252")


def test_bom_with_declared_windows_1252_is_rejected() -> None:
    with pytest.raises(EncodingRejectedError, match="BOM"):
        read_csv_bytes(b"\xef\xbb\xbfa\r\n1\r\n", "cp1252")


def test_declared_cp1252_that_is_valid_utf8_is_flagged() -> None:
    decoded = read_csv_bytes("a\r\né\r\n".encode(), "cp1252")
    assert "declared_cp1252_but_valid_utf8" in {n.code for n in decoded.notes}


def test_embedded_line_endings_and_quotes_are_preserved_exactly() -> None:
    value = 'line one\r\nline "two"\nline three\rend'
    data = ('id,evidence\r\n1,"' + value.replace('"', '""') + '"\r\n').encode()
    decoded = read_csv_bytes(data)
    assert decoded.records[1].cells == ["1", value]
    assert decoded.records[1].line_start == 2
    assert decoded.records[1].line_end == 4
    assert decoded.line_endings["crlf"] == 3
    assert decoded.line_endings["lf"] == 1


def test_byte_ranges_cover_the_file_exactly() -> None:
    data = b'a,b\r\n1,"x\r\ny"\r\n,\r\n\r\n2,z'
    decoded = read_csv_bytes(data)
    assert b"".join(data[r.byte_start : r.byte_end] for r in decoded.records) == data
    assert decoded.line_endings["unterminated_last_line"] == 1


def test_malformed_quote_is_isolated_and_parsing_resumes() -> None:
    decoded = read_csv_bytes(b'a,b\r\n1,"x"y\r\n2,z\r\n')
    fragment, after = decoded.records[1], decoded.records[2]
    assert fragment.cells is None
    assert fragment.error is not None
    assert fragment.text == '1,"x"y\r\n'
    assert after.cells == ["2", "z"]


def test_unterminated_quote_becomes_a_tail_fragment() -> None:
    decoded = read_csv_bytes(b'a,b\r\n1,z\r\n2,"never closed\r\nmore\r\n')
    assert decoded.records[1].cells == ["1", "z"]
    tail = decoded.records[2]
    assert tail.cells is None
    assert tail.text == '2,"never closed\r\nmore\r\n'
