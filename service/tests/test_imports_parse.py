"""Reading import files: formats, limits, hostile files and the checks for one row."""

from __future__ import annotations

import io
import logging
import struct
import warnings
import zipfile
import zlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.utils import timezone
from openpyxl import Workbook

from engage.imports.files import CellError, ImportFileError, read_sheet, sniff_format
from engage.imports.models import ImportKind
from engage.imports.rows import RowCleaner, import_fields, suggest_mapping

SHEET = "xl/worksheets/sheet1.xml"


def _book(*rows: list[Any], change: Callable[[Workbook], None] | None = None) -> bytes:
    """Return a workbook with these rows on its first sheet."""
    book = Workbook()
    for row in rows:
        book.active.append(row)
    if change is not None:
        change(book)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _patched(book: bytes, part: str, old: bytes, new: bytes) -> bytes:
    """Return a workbook with some text of one of its parts replaced."""
    source = zipfile.ZipFile(io.BytesIO(book))
    assert part in source.namelist()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name in source.namelist():
            data = source.read(name)
            if name == part:
                assert old in data
                data = data.replace(old, new, 1)
            target.writestr(name, data)
    return out.getvalue()


def _shared_string_book(text: bytes, repeat: int = 1) -> bytes:
    """Return a workbook whose rows all show one shared text, as Excel stores text."""
    book = _patched(
        _book(["id"]),
        SHEET,
        b"</sheetData>",
        b'<row><c t="s"><v>0</v></c></row>' * repeat + b"</sheetData>",
    )
    kind = b"officeDocument/2006/relationships"
    book = _patched(
        book,
        "xl/_rels/workbook.xml.rels",
        b"</Relationships>",
        b'<Relationship Id="rId99" Target="sharedStrings.xml" Type="http://schemas.openxmlformats.'
        b'org/%s/sharedStrings"/></Relationships>' % kind,
    )
    book = _patched(
        book,
        "[Content_Types].xml",
        b"</Types>",
        b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
        b'officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
    )
    out = io.BytesIO(book)
    with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "xl/sharedStrings.xml",
            b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>%s</t>'
            b"</si></sst>" % text,
        )
    return out.getvalue()


def _read(content: bytes) -> Any:
    """Read a file as an upload is read."""
    return read_sheet(content, sniff_format(content))


# Formats


def test_csv_with_a_byte_order_mark_and_quoted_line_breaks() -> None:
    sheet = _read('\ufeffsource_id,name\r\n\r\n 007 ,"Chess\nclub"\r\n,\r\nb,Go\r\n'.encode())

    assert sheet.headers == ["source_id", "name"]
    # Blank rows are left out, and the numbers still match the rows a spreadsheet shows.
    assert sheet.rows == [(3, ["007", "Chess\nclub"]), (5, ["b", "Go"])]


@pytest.mark.parametrize("separator", [";", "\t"])
def test_csv_from_a_spreadsheet_with_another_separator(separator: str) -> None:
    sheet = _read(f"source_id{separator}name\n1{separator}Chess, Go\n".encode())

    assert sheet.rows == [(2, ["1", "Chess, Go"])]


def test_xlsx_keeps_dates_numbers_and_text_apart() -> None:
    sheet = _read(
        _book(["id", "day", "count", "name"], ["007", datetime(2024, 9, 1, 18, 30), 12, " Chess "])
    )

    assert sheet.rows == [(2, ["007", datetime(2024, 9, 1, 18, 30), 12, "Chess"])]


def test_xlsx_reads_the_first_visible_sheet_and_not_the_active_one() -> None:
    def change(book: Workbook) -> None:
        book.active.sheet_state = "hidden"
        book.create_sheet("Clubs").append(["id"])
        book["Clubs"].append(["1"])
        book.active = book.create_sheet("Notes")

    assert _read(_book(["wrong"], ["x"], change=change)).headers == ["id"]


def test_merged_cells_are_refused_on_the_sheet_that_is_read() -> None:
    """Only the first of them has the value, so the other rows would say nothing."""

    def merge(book: Workbook) -> None:
        book.active.merge_cells("A2:A3")

    def merge_elsewhere(book: Workbook) -> None:
        book.create_sheet("Notes").merge_cells("A1:B1")

    rows = ["club", "name"], ["c-1", "A"], [None, "B"]
    with pytest.raises(ImportFileError, match="merged cells"):
        _read(_book(*rows, change=merge))
    assert _read(_book(*rows, change=merge_elsewhere)).rows == [
        (2, ["c-1", "A"]),
        (3, [None, "B"]),
    ]


def _saved_in_a_spreadsheet(book: bytes) -> bytes:
    """Return a workbook without the wish of openpyxl that all formulas are computed again."""
    return _patched(book, "xl/workbook.xml", b' fullCalcOnLoad="1"', b"")


def test_a_formula_gives_its_saved_result_and_never_its_text() -> None:
    unsaved = _book(["id", "name"], ["1", '=HYPERLINK("http://x","y")'])
    saved = _patched(unsaved, SHEET, b"<v></v>", b"<v>42</v>")

    assert _read(_saved_in_a_spreadsheet(saved)).rows == [(2, ["1", 42])]


@pytest.mark.parametrize("flag", [b"1", b"true"])
@pytest.mark.parametrize("sheet_is_last", [False, True])
def test_a_result_that_no_spreadsheet_computed_is_refused(flag: bytes, sheet_is_last: bool) -> None:
    """A library that cannot compute saves 0, and asks the spreadsheet to compute it later."""
    book = _patched(_book(["id", "name"], ["1", "=A2"]), SHEET, b"<v></v>", b"<v>0</v>")
    book = _patched(book, "xl/workbook.xml", b'OnLoad="1"', b'OnLoad="%s"' % flag)
    source, out = zipfile.ZipFile(io.BytesIO(book)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for name in sorted(source.namelist(), key=lambda name: (name == SHEET) == sheet_is_last):
            target.writestr(name, source.read(name))

    with pytest.raises(ImportFileError, match="formula without a saved result"):
        _read(out.getvalue())


def test_a_formula_without_a_saved_result_is_refused_on_the_sheet_that_is_read() -> None:
    """A leave date that nobody sees would keep someone in the club."""

    def add_elsewhere(book: Workbook) -> None:
        book.create_sheet("Notes").append(["=1+1"])

    row = ["1", '=IF(A2="","",A2)']
    unsaved = _book(["id", "name"], row)
    with pytest.raises(ImportFileError, match="formula without a saved result"):
        _read(unsaved)
    with pytest.raises(ImportFileError, match="formula without a saved result"):
        _read(_patched(unsaved, SHEET, b"<v></v>", b""))
    assert _read(_book(["id"], ["1"], change=add_elsewhere)).rows == [(2, ["1"])]
    # A spreadsheet marks the result as text, and here that text is empty.
    empty = _patched(unsaved, SHEET, b'<c r="B2">', b'<c r="B2" t="str">')
    assert _read(_saved_in_a_spreadsheet(empty)).rows == [(2, ["1"])]


def test_a_spreadsheet_error_is_not_text() -> None:
    assert _read(_book(["id", "name"], ["1", "#N/A"])).rows == [(2, ["1", CellError("#N/A")])]


def test_a_csv_renamed_to_xlsx_is_read_as_the_csv_it_is() -> None:
    """The format comes from the content, so the name in the upload does not matter."""
    assert sniff_format(b"id,name\n1,Chess\n") == "csv"
    assert _read(b"id,name\n1,Chess\n").rows == [(2, ["1", "Chess"])]
    with pytest.raises(ImportFileError, match="could not be read"):
        read_sheet(b"id,name\n1,Chess\n", "xlsx")


# Files that are refused


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("id,name\n1,Café\n".encode("cp1252"), "CSV UTF-8"),
        ("id,name\n1,Café\n".encode("utf-16"), "CSV UTF-8"),
        (b"id,name\n1,Ch\0ess\n", "CSV UTF-8"),
        (b"\xd0\xcf\x11\xe0" + b"\0" * 100, "password"),
        (b'id,name\n1,Chess\n2,"Go\n3,Bridge\n', "Row 3"),
        (b"id,name\n1," + b"x" * 200_000 + b"\n", "Row 2"),
        (b"", "empty"),
        (b"\n , \n", "empty"),
        (b"id,name\n", "no rows"),
        (b"id,Name,name\n1,a,b\n", "Columns 2 and 3"),
        (b",".join([b"c%d" % n for n in range(101)]) + b"\n" + b"1," * 100 + b"1\n", "100 columns"),
        (b"PK\x03\x04 not really a zip", "could not be read"),
        (b"id,name\n1,2\n" + b"," * 20_000, "Row 3 has too many cells"),
    ],
    ids=[
        "cp1252",
        "utf-16",
        "nul",
        "old-xls",
        "open-quote",
        "huge-cell",
        "empty",
        "blank",
        "header-only",
        "same-header",
        "too-many-columns",
        "broken-zip",
        "too-many-cells",
    ],
)
def test_a_file_that_cannot_be_used_is_refused_with_a_reason(content: bytes, message: str) -> None:
    with pytest.raises(ImportFileError, match=message) as refusal:
        _read(content)
    # The reason is stored on the batch for good, so it must not repeat the file.
    assert not {"Chess", "Caf", "Go"} & set(str(refusal.value).split())


@pytest.mark.parametrize("make", ["csv", "xlsx"])
def test_a_file_with_one_row_too_many_is_refused(make: str) -> None:
    def content(rows: int) -> bytes:
        if make == "csv":
            return b"id\n" + b"".join(b"%d\n" % n for n in range(rows))
        return _book(["id"], *[[str(n)] for n in range(rows)])

    assert len(_read(content(20_000)).rows) == 20_000
    with pytest.raises(ImportFileError, match="more than 20,000 rows"):
        _read(content(20_001))


def test_a_zip_bomb_is_refused_before_it_is_loaded() -> None:
    book = _book(["id"], ["1"])
    bomb = _patched(book, SHEET, b"</sheetData>", b" " * 60_000_000 + b"</sheetData>")

    assert len(bomb) < 100_000
    with pytest.raises(ImportFileError, match="more than 50 MB"):
        _read(bomb)


def test_a_zip_bomb_that_understates_its_size_is_refused() -> None:
    """The directory says 10 bytes, and reading the part whole would still expand 60 MB."""
    book = _book(["id"], ["1"])
    bomb = bytearray(_patched(book, "xl/styles.xml", b"</styleSheet>", b" " * 60_000_000))
    entry = bomb.rfind(b"PK\x01\x02", 0, bomb.find(b"xl/styles.xml", bomb.find(b"PK\x01\x02")))
    bomb[entry + 16 : entry + 20] = struct.pack("<L", zlib.crc32(b" " * 10))
    bomb[entry + 24 : entry + 28] = struct.pack("<L", 10)
    declared = {i.filename: i.file_size for i in zipfile.ZipFile(io.BytesIO(bytes(bomb))).filelist}
    assert declared["xl/styles.xml"] == 10

    with pytest.raises(ImportFileError, match="more than 50 MB"):
        _read(bytes(bomb))


def test_one_long_text_repeated_in_many_cells_is_refused() -> None:
    """A workbook stores a repeated text once, so its size says nothing about what it holds."""
    assert _read(_shared_string_book(b"Chess", 2)).rows == [(2, ["Chess"]), (3, ["Chess"])]
    content = _shared_string_book(b"x" * 30_000, 2_000)

    assert len(content) < 50_000
    with pytest.raises(ImportFileError, match="more than 50 MB"):
        _read(content)


_ENTITIES = (
    b'<!DOCTYPE x [<!ENTITY e0 "aaaaaaaaaa">'
    + b"".join(b'<!ENTITY e%d "%s">' % (n, b"&e%d;" % (n - 1) * 10) for n in range(1, 10))
    + b'<!ENTITY file SYSTEM "file:///etc/hosts">]>'
)


@pytest.mark.parametrize("entity", [b"&e9;", b"&file;"])
@pytest.mark.parametrize(
    ("part", "old", "new"),
    [
        (SHEET, b"<sheetPr>", b"<sheetPr>%s"),
        ("xl/sharedStrings.xml", b"<t>1</t>", b"<t>%s</t>"),
        ("[Content_Types].xml", b'ContentType="', b'ContentType="%s'),
        ("xl/workbook.xml", b'name="Sheet"', b'name="%s"'),
    ],
)
def test_xml_entities_are_refused(part: str, old: bytes, new: bytes, entity: bytes) -> None:
    content = _with_entities(_patched(_shared_string_book(b"1"), part, old, new % entity), part)

    with pytest.raises(ImportFileError, match="could not be read"):
        _read(content)


def _with_entities(book: bytes, part: str) -> bytes:
    """Declare the entities at the top of a part."""
    root = {
        SHEET: b"<worksheet",
        "xl/sharedStrings.xml": b"<sst",
        "xl/workbook.xml": b"<workbook",
        "xl/styles.xml": b"<styleSheet",
        "[Content_Types].xml": b"<Types",
    }[part]
    return _patched(book, part, root, _ENTITIES + root)


def test_a_part_that_declares_a_document_type_is_refused_even_when_nothing_uses_it() -> None:
    """No workbook has one, and the parsers do not all treat it the same."""
    for part in (SHEET, "xl/styles.xml", "xl/_rels/workbook.xml.rels"):
        root = {SHEET: b"<worksheet", "xl/styles.xml": b"<styleSheet"}.get(part, b"<Relationships")
        content = _patched(_book(["id"], ["1"]), part, root, _ENTITIES + root)
        with pytest.raises(ImportFileError, match="could not be read"):
            _read(content)


_RELATIONS = "xl/_rels/workbook.xml.rels"


@pytest.mark.parametrize(
    ("part", "end", "body"),
    [
        (SHEET, b"</sheetData>", b"<row>" + b"<c/>" * 150_001 + b"</row>"),
        (SHEET, b"</sheetData>", (b"<row>" + b"<c/>" * 1_000 + b"</row>") * 1_200),
        (SHEET, b"</sheetData>", b"<row/>" * 1_200_000),
        (SHEET, b"</sheetData>", b"<x/>" * 150_001),
        (SHEET, b"</sheetData>", b"<row a='" + b"x" * 2_000_000 + b"'/>"),
        ("xl/sharedStrings.xml", b"</sst>", b"<si/>" * 1_200_000),
        ("xl/sharedStrings.xml", b"</sst>", b"<si>" + b"<r/>" * 150_001 + b"</si>"),
        ("xl/styles.xml", b"</cellXfs>", b"<xf/>" * 150_001),
        (_RELATIONS, b"</Relationships>", b'<Relationship Id="a" Type="b"/>' * 100_001),
    ],
    ids=[
        "one-wide-row",
        "wide-rows",
        "empty-rows",
        "beside-the-rows",
        "one-long-tag",
        "shared-texts",
        "one-shared-text",
        "styles",
        "relationships",
    ],
)
def test_a_small_workbook_that_would_fill_the_memory_is_refused_early(
    part: str, end: bytes, body: bytes
) -> None:
    """12 million empty cells fit in 50 KB, and loading them takes more than a gigabyte."""
    content = _patched(_shared_string_book(b"1"), part, end, body + end)

    assert len(content) < 100_000
    with pytest.raises(ImportFileError, match="too many cells or styles"):
        _read(content)


def test_a_full_sheet_with_three_links_in_every_row_is_read() -> None:
    """Spreadsheets make a link of every address, and each one is an element and a relationship."""
    book = _patched(
        _book(["id"], ["1"]),
        SHEET,
        b"</worksheet>",
        b"""<hyperlinks>%s</hyperlinks>
        </worksheet>"""
        % (b'<hyperlink ref="C2" xmlns:r="urn:r" r:id="rId1"/>' * 60_000),
    )
    out = io.BytesIO(book)
    link = b'<Relationship Id="rId1" Type="link" Target="https://a.example" TargetMode="External"/>'
    with zipfile.ZipFile(out, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "xl/worksheets/_rels/sheet1.xml.rels",
            b"<Relationships>%s</Relationships>" % (link * 60_000),
        )

    assert _read(out.getvalue()).rows == [(2, ["1"])]


def test_a_cell_far_below_and_beside_the_table_is_left_out() -> None:
    """A library that fills the gap would build a table of billions of cells."""
    content = _patched(
        _book(["id"], ["1"]),
        SHEET,
        b"</sheetData>",
        b'<row r="1048576"><c r="XFD1048576" t="n"><v>1</v></c></row></sheetData>',
    )

    assert _read(content).rows == [(2, ["1"])]


def test_reading_never_repeats_a_cell_in_a_warning_or_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def change(book: Workbook) -> None:
        book.active["B2"].number_format = "yyyy-mm-dd"

    bad_date = _book(["id", "day"], ["1", 99999999999], change=change)
    broken = _patched(_book(["id"], ["1"]), SHEET, b"</sheetData>", b"<secret-value")
    with warnings.catch_warnings(record=True) as shown, caplog.at_level(logging.DEBUG):
        assert _read(bad_date).rows == [(2, ["1", CellError("#VALUE!")])]
        with pytest.raises(ImportFileError):
            _read(broken)

    assert not shown
    assert "secret-value" not in caplog.text


# Columns


def test_columns_are_suggested_by_their_name() -> None:
    headers = ["Club Source ID", "Title*", "Starts at", "Notes", "title"]

    assert suggest_mapping(ImportKind.EVENTS, headers) == {
        "Club Source ID": "club_source_id",
        "Title*": "title",
        "Starts at": "starts_at",
    }


def test_required_columns_of_each_kind() -> None:
    required = {kind: [n for n, need in import_fields(kind).items() if need] for kind in ImportKind}

    assert required == {
        "clubs": ["source_id", "name"],
        "people": ["source_id", "subject", "display_name"],
        "memberships": ["club_source_id", "person_source_id"],
        "events": ["source_id", "club_source_id", "title", "starts_at", "ends_at"],
        "attendance": ["event_source_id", "person_source_id"],
    }


# Rows


def _sample(kind: str) -> dict[str, Any]:
    """Return a row with every column of a kind filled in."""
    values: dict[str, Any] = {name: "x-1" for name in import_fields(kind)}
    values |= {
        "slug": "chess",
        "category": "academic",
        "membership_policy": "open",
        "visibility": "listed",
        "status": "active",
        "contact_email": "chess@example.edu",
        "website_url": "https://example.edu",
        "role": "officer",
        "timezone": "America/New_York",
        "starts_at": "2024-09-01 18:00",
        "ends_at": "2024-09-01 20:00",
        "checked_in_at": "2024-09-01 18:05",
        "joined_on": "2023-09-01",
        "left_on": "2024-05-01",
    }
    if kind == ImportKind.EVENTS:
        values["category"] = "social"
    return {name: values[name] for name in import_fields(kind)}


ID_COLUMNS = [
    (kind, column)
    for kind in ImportKind
    for column in import_fields(kind)
    if column == "subject" or column.endswith("source_id")
]


@pytest.mark.parametrize(("kind", "column"), ID_COLUMNS)
@pytest.mark.parametrize("cell", [7, 12345678901234567890.0, date(2024, 9, 1), True])
def test_an_identifier_must_be_a_text_cell_in_every_kind_of_file(
    kind: str, column: str, cell: Any
) -> None:
    cleaner = RowCleaner(kind)
    assert cleaner.clean(_sample(kind))[1] == []

    _, errors = cleaner.clean({**_sample(kind), column: cell})

    assert errors == [
        {"field": column, "code": "not_text", "message": "Format this column as text."}
    ]


@pytest.mark.parametrize(("kind", "column"), ID_COLUMNS)
@pytest.mark.parametrize("cell", ["1.23457E+11", "1,23457E+11", "1E+11", "1.23457e+11"])
def test_an_identifier_that_a_spreadsheet_shortened_is_an_error(
    kind: str, column: str, cell: str
) -> None:
    """Two long numbers can become the same short one, and then a row names the wrong person."""
    _, errors = RowCleaner(kind).clean({**_sample(kind), column: cell})

    assert [(e["field"], e["code"]) for e in errors] == [(column, "shortened")]


@pytest.mark.parametrize("cell", ["12e4", "12E4", "1E11", "9e107d9d", "0012", "a1.5E+11", "1+E11"])
def test_an_identifier_that_only_looks_like_a_number_is_kept(cell: str) -> None:
    values, errors = RowCleaner(ImportKind.PEOPLE).clean(
        {**_sample(ImportKind.PEOPLE), "source_id": cell}
    )

    assert (values["source_id"], errors) == (cell, [])


def test_a_blank_cell_says_nothing_and_labels_work_as_values() -> None:
    values, errors = RowCleaner(ImportKind.CLUBS).clean(
        {
            "source_id": "007",
            "name": 1984.0,
            "description": None,
            "category": "Arts & Media",
            "membership_policy": "APPROVAL REQUIRED",
            "slug": "Book-Club",
        }
    )

    assert errors == []
    assert values == {
        "source_id": "007",
        "name": "1984",
        "category": "arts_media",
        "membership_policy": "approval",
        "slug": "book-club",
    }


def test_a_row_with_errors_keeps_what_the_file_says() -> None:
    values, errors = RowCleaner(ImportKind.CLUBS).clean(
        {"source_id": 7, "category": "Yachting", "status": "archived", "contact_email": "nobody"}
    )

    assert values == {
        "source_id": "7",
        "category": "Yachting",
        "status": "archived",
        "contact_email": "nobody",
    }
    assert {e["field"]: e["code"] for e in errors} == {
        "source_id": "not_text",
        "name": "required",
        "category": "not_listed",
        "status": "not_listed",
        "contact_email": "invalid",
    }


def test_a_spreadsheet_error_is_an_error_even_in_a_column_that_can_be_empty() -> None:
    _, errors = RowCleaner(ImportKind.CLUBS).clean(
        {"source_id": "1", "name": "Chess", "description": CellError("#REF!")}
    )

    assert [(e["field"], e["code"]) for e in errors] == [("description", "cell_error")]


@pytest.mark.parametrize(
    ("starts", "zone", "expected"),
    [
        ("2024-07-01 18:00", "America/New_York", datetime(2024, 7, 1, 22, tzinfo=UTC)),
        (datetime(2024, 7, 1, 18), "America/New_York", datetime(2024, 7, 1, 22, tzinfo=UTC)),
        ("2024-07-01T18:00:00+02:00", "America/New_York", datetime(2024, 7, 1, 16, tzinfo=UTC)),
        ("2024-07-01 18:00", None, datetime(2024, 7, 1, 16, tzinfo=UTC)),
    ],
)
def test_event_times_use_the_zone_of_the_row_and_then_the_campus(
    starts: Any, zone: str | None, expected: datetime, settings: Any
) -> None:
    settings.TIME_ZONE = "Europe/Berlin"
    timezone.get_default_timezone.cache_clear()
    try:
        values, errors = RowCleaner(ImportKind.EVENTS).clean(
            {
                "source_id": "e",
                "club_source_id": "c",
                "title": "Gala",
                "starts_at": starts,
                "ends_at": datetime(2024, 7, 2, 12),
                "timezone": zone,
            }
        )
    finally:
        timezone.get_default_timezone.cache_clear()

    assert errors == []
    assert values["starts_at"] == expected.isoformat()


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"starts_at": 45000.5}, "starts_at"),
        ({"starts_at": "01/09/2024"}, "starts_at"),
        ({"starts_at": "2024-13-40"}, "starts_at"),
        ({"ends_at": "2024-09-01 17:00"}, "ends_at"),
        ({"timezone": "Mars/Base"}, "timezone"),
        ({"starts_at": "0001-01-01 00:00", "timezone": "Asia/Tokyo"}, "starts_at"),
        ({"starts_at": "0001-01-01T00:00:00Z"}, "starts_at"),
        ({"starts_at": "0202-09-01 18:00"}, "starts_at"),
        ({"starts_at": "2024-09-01"}, "starts_at"),
        ({"starts_at": "20240901"}, "starts_at"),
        ({"starts_at": "2024-W35-7"}, "starts_at"),
        ({"starts_at": datetime(1899, 12, 31, 23, 59)}, "starts_at"),
    ],
)
def test_an_event_time_that_cannot_be_right_is_an_error(change: dict[str, Any], field: str) -> None:
    _, errors = RowCleaner(ImportKind.EVENTS).clean({**_sample(ImportKind.EVENTS), **change})

    assert [e["field"] for e in errors] == [field]


@pytest.mark.parametrize(
    ("cell", "is_questioned"),
    [
        (datetime(2024, 4, 1), True),
        ("2024-04-01 00:00:00", True),
        ("2024-04-01T00:00", True),
        ("2024-04-01 00:00:00.000", True),
        (datetime(2024, 4, 1, 0, 1), False),
        ("2024-04-01 12:00", False),
        # With an offset the time was meant. This one is 8 pm in New York.
        ("2024-04-01T00:00:00Z", False),
        ("no time", False),
        ("2024-13-40 00:00", False),
        (None, False),
    ],
)
def test_midnight_without_an_offset_is_questioned(cell: Any, is_questioned: bool) -> None:
    # Many events end at midnight, so an end is never questioned.
    cells = {"title": "2024-04-01 00:00", "starts_at": cell, "ends_at": "2024-04-02 00:00"}

    remarks = RowCleaner(ImportKind.EVENTS).remarks(cells)

    assert [(e["field"], e["code"]) for e in remarks] == (
        [("starts_at", "midnight")] if is_questioned else []
    )


@pytest.mark.parametrize(
    ("kind", "field"),
    [
        (ImportKind.MEMBERSHIPS, "joined_on"),
        (ImportKind.MEMBERSHIPS, "left_on"),
        (ImportKind.EVENTS, "starts_at"),
        (ImportKind.ATTENDANCE, "checked_in_at"),
    ],
)
@pytest.mark.parametrize(
    ("day", "is_refused"), [("0001-01-01", True), ("1900-01-01", True), ("1900-01-02", False)]
)
def test_a_date_that_stands_for_an_empty_one_is_refused(
    kind: ImportKind, field: str, day: str, is_refused: bool
) -> None:
    """SQL Server writes 1900-01-01 when it has no date, and other systems the year 1."""
    text = f"{day} 00:00:00" if field.endswith("_at") else day
    row = {**_sample(kind), "joined_on": day} if field == "left_on" else _sample(kind)

    for cell in (text, datetime.fromisoformat(day)):
        _, errors = RowCleaner(kind).clean({**row, field: cell})

        messages = [e["message"] for e in errors]
        assert messages == (
            ["This date seems to stand for an empty one. Engage takes dates after 1900-01-01."]
            if is_refused
            else []
        )
