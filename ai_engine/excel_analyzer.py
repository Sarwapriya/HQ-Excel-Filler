"""Read header cells from a template. Only headers and formats leave this module,
never data values, so no report data reaches the AI provider."""
from openpyxl import load_workbook


def read_template(path, sheet: str | None = None, header_row: int | None = None) -> dict:
    wb = load_workbook(path)
    try:
        ws = wb[sheet] if sheet else wb.worksheets[0]
        row = header_row or _find_header_row(ws)
        headers = []
        for cell in ws[row]:
            if cell.value is None or not str(cell.value).strip():
                continue
            headers.append({
                "cell": cell.coordinate,
                "header": " ".join(str(cell.value).split()),
                "number_format": ws.cell(row + 1, cell.column).number_format,
            })
        if not headers:
            raise ValueError(f"No headers were found in row {row} of sheet '{ws.title}'.")
        return {"sheet": ws.title, "header_row": row, "headers": headers}
    finally:
        wb.close()


def _find_header_row(ws, scan: int = 30) -> int:
    """The row with the most text cells near the top; the earliest wins a tie."""
    best, best_count = 1, 0
    for number, row in enumerate(ws.iter_rows(min_row=1, max_row=min(scan, ws.max_row)), 1):
        count = sum(isinstance(c.value, str) and bool(c.value.strip())
                    and not c.value.startswith("=") for c in row)
        if count > best_count:
            best, best_count = number, count
    return best
