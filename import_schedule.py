import argparse
import csv
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from supabase_db import SupabaseDB, SupabaseError

WEEKDAYS = {day: index for index, day in enumerate(("mon", "tue", "wed", "thu", "fri", "sat", "sun"))}
TIME_RANGE = re.compile(r"(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})")
OUTPUT = Path(__file__).with_name("teacher-schedule.json")


def parse_schedule(rows, monday):
    slots = []
    keys = set()
    weekday = None
    for number, row in enumerate(rows, 1):
        day = row[0].strip().casefold() if row else ""
        if day in WEEKDAYS:
            weekday = WEEKDAYS[day]
        match = TIME_RANGE.fullmatch(row[3].strip()) if len(row) > 3 else None
        if not match:
            continue
        if weekday is None:
            raise ValueError(f"Dòng {number}: không xác định được thứ ở cột A.")
        h1, m1, h2, m2 = map(int, match.groups())
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if max(h1, h2) >= 24 or max(m1, m2) >= 60 or end <= start:
            raise ValueError(f"Dòng {number}: khung giờ cột D không hợp lệ.")
        total = row[4].strip() if len(row) > 4 else ""
        if not total:
            continue
        if not re.fullmatch(r"[0-9]+", total):
            raise ValueError(f"Dòng {number}: cột E phải là số nguyên không âm.")
        day = (monday + timedelta(days=weekday)).isoformat()
        key = day, start, end
        if key in keys:
            raise ValueError(f"Dòng {number}: ngày và khung giờ bị trùng.")
        keys.add(key)
        slots.append(dict(date=day, start=start, end=end, registered=int(total)))
    if not slots:
        raise ValueError("Không tìm thấy ca có tổng số giáo viên ở cột E.")
    return sorted(slots, key=lambda slot: (slot["date"], slot["start"], slot["end"]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Đọc CSV của tab T12/2026-LLV.")
    parser.add_argument("csv_file", nargs="?", type=Path)
    parser.add_argument("--week-start", type=date.fromisoformat,
                        help="Ngày thứ Hai của tuần mà cột E đang hiển thị, theo định dạng YYYY-MM-DD.")
    parser.add_argument("--supabase", action="store_true",
                        help="Gửi dữ liệu ca đến project Supabase đã cấu hình.")
    options = parser.parse_args()
    if options.csv_file and (not options.week_start or options.week_start.weekday() != 0):
        parser.error("Khi nhập CSV, --week-start phải là ngày thứ Hai.")
    if not options.csv_file and (not options.supabase or options.week_start):
        parser.error("Cung cấp CSV và --week-start, hoặc dùng --supabase để gửi lịch local hiện tại.")
    try:
        if options.csv_file:
            with options.csv_file.open(encoding="utf-8-sig", newline="") as source:
                schedule = parse_schedule(csv.reader(source), options.week_start)
        else:
            schedule = json.loads(OUTPUT.read_text(encoding="utf-8"))
        if options.supabase:
            database = SupabaseDB.from_environment()
            if not database:
                parser.error("Configure SUPABASE_URL and SUPABASE_SECRET_KEY first.")
            slots = [dict(date=slot["date"], start=slot["start"], end=slot["end"],
                          registered=slot["registered"] if "registered" in slot else len(slot["teachers"]))
                     for slot in schedule]
            imported = database.call("import_slots", p_slots=slots)
            print(f"Imported {imported} date/time rows into Supabase.")
        else:
            temporary = OUTPUT.with_suffix(".tmp")
            temporary.write_text(json.dumps(schedule, indent=2), encoding="utf-8")
            temporary.replace(OUTPUT)
            print(f"Imported {len(schedule)} date/time rows into {OUTPUT.name}.")
    except (OSError, ValueError, SupabaseError) as error:
        parser.exit(1, f"{error}\n")
