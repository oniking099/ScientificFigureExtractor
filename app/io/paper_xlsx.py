"""Save a paper XLSX with Excel's per-cell setting for intentional numeric-looking text."""
from pathlib import Path
from tempfile import NamedTemporaryFile, SpooledTemporaryFile
from zipfile import ZipFile

from openpyxl.xml.functions import Element, SubElement, fromstring, tostring

from app.core.task_feedback import check_stop


def _literal_ranges(sheet):
    """Only the explicitly marked text cells, compressed into vertical ranges."""
    for column in sheet.iter_cols():
        start = end = None
        for cell in column:
            if cell.data_type == "s" and cell.number_format == "@":
                if start is None:
                    start = cell.coordinate
                end = cell.coordinate
            elif start is not None:
                yield start if start == end else f"{start}:{end}"
                start = end = None
        if start is not None:
            yield start if start == end else f"{start}:{end}"


def _mark_literal_ranges(xml, ranges):
    # openpyxl can read/write native scalar cells, but its worksheet writer
    # does not serialize ignoredErrors. Insert only the number-as-text flags.
    root = fromstring(xml)
    ns = root.tag.rpartition("}")[0] + "}"
    ignored = Element(ns + "ignoredErrors")
    for i in range(0, len(ranges), 256):
        SubElement(ignored, ns + "ignoredError", sqref=" ".join(ranges[i:i + 256]), numberStoredAsText="1")
    successors = {"smartTags", "drawing", "legacyDrawing", "legacyDrawingHF", "picture",
                  "oleObjects", "controls", "webPublishItems", "tableParts", "extLst"}
    position = next((i for i, child in enumerate(root) if child.tag.rpartition("}")[2] in successors), len(root))
    root.insert(position, ignored)
    return tostring(root)


def save_paper_xlsx(workbook, path):
    path = Path(path)
    sheet = workbook["Sheet1"]
    ranges = list(_literal_ranges(sheet))
    with NamedTemporaryFile(dir=path.parent, prefix=".sfe-", suffix=".xlsx", delete=False) as staged:
        temporary = Path(staged.name)
    try:
        if ranges:
            with SpooledTemporaryFile(max_size=8 * 1024 * 1024, dir=path.parent) as stream:
                workbook.save(stream)
                member = sheet.path.lstrip("/")
                with ZipFile(stream) as original, ZipFile(temporary, "w") as output:
                    for entry in original.infolist():
                        check_stop()
                        data = original.read(entry)
                        if entry.filename == member:
                            data = _mark_literal_ranges(data, ranges)
                        output.writestr(entry, data)
        else:
            workbook.save(temporary)
        check_stop()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
