"""Read an uploaded CSV or XLSX file into rows of plain cells, within fixed limits.

An upload is untrusted. The limits hold before a file is loaded, because a small workbook can
expand to gigabytes, and every refusal is a plain sentence that never repeats what the file says.
"""

from __future__ import annotations

import csv
import io
import logging
import warnings
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any
from xml.parsers import expat

from django.conf import settings
from openpyxl import load_workbook
from openpyxl.xml.constants import SHEET_MAIN_NS

from .models import ImportBatch

logger = logging.getLogger("engage.imports")

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
# The most a workbook may expand to, and the most text that the rows of any file may hold.
MAX_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_COLUMNS = 100
MAX_HEADER_LENGTH = 200
# The last row that a spreadsheet can have, and the most cells in one row.
_LAST_ROW = 1_048_576
_LAST_COLUMN = 16_384
# What a workbook may hold in all its parts. 50 MB can be 12 million empty cells, which take over a
# gigabyte once they are loaded. A filled cell is two or three elements, so this is about 500,000
# cells, and at this number no part costs more than about 150 MB.
_MAX_ELEMENTS = 1_200_000
# The most attributes that are loaded at the same time: those of one row or one shared text, or of
# everything around them. An element costs as much as four. 20,000 rows can have three links each.
_MAX_LOADED = 600_000
_ELEMENT_COST = 4
# Expat keeps one tag in memory until it ends. A real one is far shorter.
_MAX_TAG_BYTES = 1 << 20
_PIECE_BYTES = 1 << 16

_TOO_LARGE = "This file expands to more than 50 MB. Split it into smaller files."
_UNREADABLE_XLSX = "This workbook could not be read. Save it again as XLSX or as CSV UTF-8."
_TOO_COMPLEX = (
    "This workbook has too many cells or styles. Keep only the sheet and the columns you need, or "
    "save the sheet as CSV UTF-8."
)
_MERGED_CELLS = (
    "This sheet has merged cells. Unmerge them, fill in each cell and upload the file again."
)
_NO_RESULT = (
    "This sheet has a formula without a saved result. Open the file in a spreadsheet program, save "
    "it and upload it again."
)
_NOT_UTF8 = "This file could not be read as text. Save it as CSV UTF-8 or as XLSX."


class ImportFileError(Exception):
    """A file that cannot be read. The message is written for staff and is safe to store."""


@dataclass(frozen=True)
class CellError:
    """A cell that shows a spreadsheet error, such as #N/A, instead of a value."""

    text: str


@dataclass(frozen=True)
class Sheet:
    """The contents of a file.

    Attributes:
        headers: The column names. A column with no name has an empty one.
        rows: The row number in the file and the cells, for each row that is not blank. A cell is
            text, a number, a date, a ``CellError`` or None.
    """

    headers: list[str]
    rows: list[tuple[int, list[Any]]]


def sniff_format(content: bytes) -> ImportBatch.FileFormat:
    """Tell the format from the first bytes, because a file name can say anything.

    Args:
        content: The uploaded file.

    Returns:
        The format to read the file as.

    Raises:
        ImportFileError: If the file is an old or password-protected workbook, or is not text.
    """
    if content.startswith(b"PK\x03\x04"):
        return ImportBatch.FileFormat.XLSX
    if content.startswith(b"\xd0\xcf\x11\xe0"):
        raise ImportFileError(
            "This is an old or password-protected workbook. Save it as XLSX without a password."
        )
    if b"\0" in content:
        raise ImportFileError(_NOT_UTF8)
    return ImportBatch.FileFormat.CSV


def read_sheet(content: bytes, file_format: str) -> Sheet:
    """Read a file. Only the first visible sheet of a workbook is read.

    Args:
        content: The uploaded file.
        file_format: The format it was stored with.

    Returns:
        The column names and the rows.

    Raises:
        ImportFileError: If the file cannot be read or is over a limit.
    """
    if file_format == ImportBatch.FileFormat.XLSX:
        rows = _xlsx_rows(content)
    else:
        rows = _csv_rows(content)
    return _bounded_sheet(rows)


def _bounded_sheet(rows: Iterable[list[Any]]) -> Sheet:
    """Split off the header and collect the rows that are not blank, within the limits.

    Args:
        rows: Every row of the file in order, blank ones included.

    Returns:
        The sheet.

    Raises:
        ImportFileError: If the header is missing or unusable, or a limit is passed.
    """
    limit: int = settings.ENGAGE_IMPORT_MAX_ROWS
    headers: list[str] | None = None
    found: list[tuple[int, list[Any]]] = []
    text_size = 0
    for number, raw in enumerate(rows, start=1):
        # A workbook can have a million blank rows between two filled ones, so skip those fast.
        if raw.count(None) == len(raw):
            continue
        cells = [_tidy(cell) for cell in raw]
        while cells and cells[-1] is None:
            cells.pop()
        if not cells:
            continue
        if headers is None:
            headers = _checked_headers(cells)
            continue
        if len(found) == limit:
            raise ImportFileError(
                f"This file has more than {limit:,} rows. Split it into smaller files."
            )
        # A workbook can repeat one long text in every cell, so the file size does not bound this.
        text_size += sum(len(cell) for cell in cells if isinstance(cell, str))
        if text_size > MAX_EXPANDED_BYTES:
            raise ImportFileError(_TOO_LARGE)
        found.append((number, cells))
    if headers is None:
        raise ImportFileError("This file is empty.")
    if not found:
        raise ImportFileError("This file has no rows under the column names.")
    return Sheet(headers=headers, rows=found)


def _tidy(cell: Any) -> Any:
    """Return a cell without surrounding spaces, and None for a blank one."""
    if isinstance(cell, str):
        return cell.strip() or None
    return cell


def _checked_headers(cells: list[Any]) -> list[str]:
    """Return the column names, or refuse a header row that cannot be used.

    A column is mapped by its name, so two columns cannot share one. The messages use column
    numbers, because a file without a header row has a person's data in this place.

    Args:
        cells: The first row that is not blank.

    Returns:
        The names, with an empty one for a column that has none.

    Raises:
        ImportFileError: If there are too many columns, or a name is repeated or too long.
    """
    headers = ["" if cell is None else str(cell) for cell in cells]
    if len(headers) > MAX_COLUMNS:
        raise ImportFileError(
            f"This file has more than {MAX_COLUMNS} columns. Delete the ones you do not need."
        )
    seen: dict[str, int] = {}
    for number, header in enumerate(headers, start=1):
        if len(header) > MAX_HEADER_LENGTH:
            raise ImportFileError(f"The name of column {number} is too long. Shorten it.")
        if not header:
            continue
        first = seen.setdefault(header.casefold(), number)
        if first != number:
            raise ImportFileError(
                f"Columns {first} and {number} have the same name. Rename one of them."
            )
    return headers


def _csv_rows(content: bytes) -> Iterator[list[Any]]:
    """Yield every row of a CSV file, blank ones included.

    The separator is the comma, semicolon or tab that the first line uses most, because a
    spreadsheet writes the one its country uses.

    Args:
        content: The uploaded file.

    Yields:
        The cells of each row.

    Raises:
        ImportFileError: If the text is not UTF-8 or the quotation marks do not match.
    """
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportFileError(_NOT_UTF8) from None
    first_line = text.lstrip().split("\n", 1)[0]
    delimiter = max(",;\t", key=first_line.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    number = 1
    try:
        for cells in reader:
            if len(cells) > _LAST_COLUMN:
                raise ImportFileError(f"Row {number} has too many cells. Delete the empty ones.")
            yield cells
            number += 1
    except csv.Error:
        raise ImportFileError(
            f"Row {number} could not be read. Check its quotation marks."
        ) from None


class _PartGuard:
    """Counts what is in the parts of a workbook, and refuses one that costs too much to load.

    openpyxl loads the rows and the shared texts one by one, and everything else whole. A part with
    a document type is refused, because a workbook has none and entities are declared there.
    """

    # The elements that are loaded one by one, and how deep they are.
    _RECORDS = {f"{SHEET_MAIN_NS}}}row": 3, f"{SHEET_MAIN_NS}}}si": 2}
    _CELL, _FORMULA, _VALUE, _MERGED, _CALCULATION = (
        f"{SHEET_MAIN_NS}}}{name}" for name in ("c", "f", "v", "mergeCell", "calcPr")
    )

    def __init__(self) -> None:
        """Start counting for one workbook."""
        self._elements = 0
        # Whether the workbook asks for new results of all its formulas when it is opened.
        self.needs_new_results = False
        self.start_part()

    def start_part(self) -> None:
        """Start reading the next part."""
        # What makes a sheet unfit to import. Empty when nothing does.
        self.problem = ""
        self.has_formula = False
        self._can_be_empty = self._needs_result = False
        self._fed = 0
        self._depth = self._record_depth = 0
        self._in_record = self._around = 0
        self._parser = expat.ParserCreate(namespace_separator="}")
        self._parser.StartElementHandler = self._start
        self._parser.EndElementHandler = self._end
        self._parser.StartDoctypeDeclHandler = self._refuse_document_type

    def feed(self, piece: bytes, *, last: bool = False) -> None:
        """Read the next bytes of the part.

        Args:
            piece: The bytes.
            last: Whether the part ends here.

        Raises:
            ImportFileError: If the part is not valid XML or holds too much.
        """
        try:
            self._parser.Parse(piece, last)
        except expat.ExpatError:
            raise ImportFileError(_UNREADABLE_XLSX) from None
        self._fed += len(piece)
        if self._fed - self._parser.CurrentByteIndex > _MAX_TAG_BYTES:
            raise ImportFileError(_TOO_COMPLEX)

    def _start(self, name: str, attributes: dict[str, str]) -> None:
        """Count an element."""
        self._elements += 1
        self._depth += 1
        cost = _ELEMENT_COST + len(attributes)
        if self._record_depth:
            self._in_record += cost
        elif self._RECORDS.get(name) == self._depth:
            self._record_depth = self._depth
            self._in_record = cost
        else:
            self._around += cost
        if self._elements > _MAX_ELEMENTS or max(self._in_record, self._around) > _MAX_LOADED:
            raise ImportFileError(_TOO_COMPLEX)
        if name == self._CELL:
            # A spreadsheet marks a result that is text, which can be an empty one.
            self._can_be_empty = attributes.get("t") == "str"
            self._needs_result = False
        elif name == self._FORMULA:
            self.has_formula = True
            self._needs_result = not self._can_be_empty
        elif name == self._VALUE and self._needs_result:
            self._parser.CharacterDataHandler = self._find_result
        elif name == self._MERGED:
            self.problem = _MERGED_CELLS
        elif name == self._CALCULATION:
            self.needs_new_results = attributes.get("fullCalcOnLoad") in ("1", "true")

    def _find_result(self, text: str) -> None:
        """Note that the formula of this cell has a saved result."""
        self._needs_result = False

    def _end(self, name: str) -> None:
        """Leave an element."""
        if name == self._VALUE:
            self._parser.CharacterDataHandler = None
        elif name == self._CELL and self._needs_result:
            self.problem = _NO_RESULT
        if self._depth == self._record_depth:
            self._record_depth = 0
        self._depth -= 1

    def _refuse_document_type(self, *args: object) -> None:
        """Refuse a part that declares a document type."""
        raise ImportFileError(_UNREADABLE_XLSX)


def _check_workbook(content: bytes) -> dict[str, str]:
    """Refuse a workbook that costs too much to load, before openpyxl loads it.

    The sizes in a zip directory are written by whoever made the file, and reading a member whole
    expands all of it whatever the directory says. So each member is expanded here in small pieces
    and counted.

    Args:
        content: The uploaded file.

    Returns:
        Why a sheet cannot be imported, by the name of its part. Only one sheet is read, so the
        caller decides whether it matters.

    Raises:
        ImportFileError: If the workbook is over a limit, is damaged, or a size in its directory is
            false.
    """
    problems: dict[str, str] = {}
    with_formulas: list[str] = []
    total = 0
    guard = _PartGuard()
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        members = archive.infolist()
        if sum(member.file_size for member in members) > MAX_EXPANDED_BYTES:
            raise ImportFileError(_TOO_LARGE)
        for member in members:
            if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ImportFileError(_UNREADABLE_XLSX)
            declared = member.file_size
            member.file_size = MAX_EXPANDED_BYTES + 1  # Reading stops at this size.
            expanded = 0
            is_xml = member.filename.lower().endswith((".xml", ".rels", ".vml"))
            guard.start_part()
            with archive.open(member) as stream:
                while piece := stream.read(_PIECE_BYTES):
                    expanded += len(piece)
                    if total + expanded > MAX_EXPANDED_BYTES:
                        raise ImportFileError(_TOO_LARGE)
                    if is_xml:
                        guard.feed(piece)
            if is_xml:
                guard.feed(b"", last=True)
                problems[member.filename] = guard.problem
                if guard.has_formula:
                    with_formulas.append(member.filename)
            if expanded != declared:
                raise ImportFileError(_UNREADABLE_XLSX)
            total += expanded
    if guard.needs_new_results:
        # A library that cannot compute saves 0 as the result, and asks for the real one this way.
        # Some write the same into every file, so it says nothing about a sheet without a formula.
        problems |= {name: problems[name] or _NO_RESULT for name in with_formulas}
    return problems


def _xlsx_rows(content: bytes) -> Iterator[list[Any]]:
    """Yield every row of the first visible sheet, blank ones included.

    openpyxl reads the large parts with defusedxml, which is installed for that. A formula gives
    its last saved result. A sheet with a formula that has none, or with merged cells, is refused,
    because some of its cells would seem to be empty.

    Args:
        content: The uploaded file.

    Yields:
        The cells of each row.

    Raises:
        ImportFileError: If the workbook is too large or cannot be read.
    """
    try:
        problems = _check_workbook(content)
        # A warning can quote the value of a cell, and warnings reach the log.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            workbook = load_workbook(
                io.BytesIO(content), read_only=True, data_only=True, keep_links=False
            )
            sheet: Any = next(
                (sheet for sheet in workbook.worksheets if sheet.sheet_state == "visible"), None
            )
            if sheet is None:
                raise ImportFileError("This workbook has no visible sheet.")
            if problem := problems.get(sheet._worksheet_path):
                raise ImportFileError(problem)
            # The size a sheet states can be wrong. One column more than the limit shows an excess.
            sheet.reset_dimensions()
            for cells in sheet.iter_rows(max_row=_LAST_ROW, max_col=MAX_COLUMNS + 1):
                yield [
                    CellError(str(cell.value)) if cell.data_type == "e" else cell.value
                    for cell in cells
                ]
    except ImportFileError:
        raise
    except Exception as exc:
        # The parsers raise many types on a damaged file, and their text can quote it.
        logger.warning("An uploaded workbook could not be read (%s)", type(exc).__name__)
        raise ImportFileError(_UNREADABLE_XLSX) from None
