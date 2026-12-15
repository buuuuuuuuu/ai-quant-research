"""Keep Excel bounded. The corresponding CSV always contains all rows."""

# openpyxl holds cells in memory until the workbook is saved.
MAX_DETAIL_CELLS = 200_000
PREVIEW_ROWS = 5_000


def write_detail(writer, frame, sheet: str, csv_name: str) -> None:
    if frame.size > MAX_DETAIL_CELLS or len(frame) > 1_048_575:
        limit = min(PREVIEW_ROWS, MAX_DETAIL_CELLS // max(len(frame.columns), 1))
        book = writer.book
        if "导出说明" not in book.sheetnames:
            notes = book.create_sheet("导出说明", 0)
            notes.append(["以下工作表仅含预览", "总行数", "展示前几行", "完整数据文件"])
        book["导出说明"].append([sheet, len(frame), limit, csv_name])
        frame = frame.head(limit)
    frame.to_excel(writer, sheet_name=sheet, index=False)
