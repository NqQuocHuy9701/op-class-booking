import re
import unicodedata
from datetime import date, time
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STATUS_LABELS = {
    "new": "Chờ xác nhận", "confirmed": "Xác nhận phỏng vấn", "cancelled": "Hủy",
    "false": "False", "result_ready": "Đã có kết quả",
}
COLUMNS = (
    ("Ứng viên", 29), ("Số điện thoại", 18), ("Ngày phỏng vấn", 18),
    ("Bắt đầu", 12), ("Kết thúc", 12), ("Chương trình", 22),
    ("Giáo viên được phân", 29), ("Trạng thái", 24), ("Ghi chú", 42), ("Lý do hủy", 38),
)


def search_text(value):
    text = unicodedata.normalize("NFD", str(value or ""))
    return "".join(char for char in text if not unicodedata.category(char).startswith("M")).lower().replace("đ", "d")


def export_interviews(bookings, status, query):
    keyword = search_text(query)
    phone_query = re.sub(r"[^0-9]", "", query) if re.fullmatch(r"[+0-9\s().-]+", query) else ""
    rows = [
        booking for booking in reversed(bookings)
        if (not status or (booking.get("status") or "new") == status)
        and (not query or keyword in search_text(booking.get("student"))
             or (phone_query and phone_query in re.sub(r"[^0-9]", "", booking.get("phone") or "")))
    ]
    if not rows:
        return None

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Danh sách phỏng vấn"
    sheet.append([label for label, _ in COLUMNS])
    sheet.row_dimensions[1].height = 24
    header_fill = PatternFill("solid", fgColor="214A82")
    header_font = Font(bold=True, color="FFFFFF")
    for cell, (_, width) in zip(sheet[1], COLUMNS):
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center")
        sheet.column_dimensions[cell.column_letter].width = width

    wrap = Alignment(vertical="top", wrap_text=True)
    for index, booking in enumerate(rows, 2):
        fields = (
            booking["student"], booking["phone"], date.fromisoformat(booking["date"]),
            time(*divmod(booking["start"], 60)), time(*divmod(booking["end"], 60)),
            booking["program"], (booking.get("assignedTeacher") or {}).get("name"),
            STATUS_LABELS.get(booking.get("status") or "new", booking.get("status")),
            booking.get("note"), booking.get("cancelReason"),
        )
        for column, value in enumerate(fields, 1):
            cell = sheet.cell(index, column)
            if isinstance(value, str):
                # User-entered values must stay literal text, even if they start with '='.
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"
            else:
                cell.value = value
            cell.alignment = wrap
        sheet.cell(index, 2).number_format = "@"
        sheet.cell(index, 3).number_format = "dd/mm/yyyy"
        for column in (4, 5):
            sheet.cell(index, column).number_format = "hh:mm"

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{sheet.max_row}"
    data = BytesIO()
    workbook.save(data)
    return data.getvalue()
