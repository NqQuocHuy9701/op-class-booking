import hmac
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit
from booking_export import STATUS_LABELS, XLSX_CONTENT_TYPE, export_interviews
from supabase_db import SupabaseDB, SupabaseError

ROOT = Path(__file__).resolve().parent
DB = ROOT / "bookings.sqlite3"
SCHEDULE = ROOT / "teacher-schedule.json"
SUPABASE = None
HOST = os.environ.get("BOOKING_HOST", "127.0.0.1")
HOSTED = HOST == "0.0.0.0"
VN = timezone(timedelta(hours=7))
SESSION_AGE = 8 * 60 * 60
CODES = {
    "sale": os.environ.get("BOOKING_SALE_CODE", "SALE-DEMO"),
    "operations": os.environ.get("BOOKING_CTV_CODE", "CTV-DEMO"),
}
SUPABASE_ADMIN_CODE = os.environ.get("BOOKING_CTV_CODE", "").strip()
SESSIONS = {}
SESSION_LOCK = Lock()
STATUSES = {"confirmed", "cancelled", "false", "result_ready"}
CTV_SUFFIX = "ctvvh"
TEACHER_SUFFIX = "_gvvh"
LOGIN_ERROR = "Thông tin đăng nhập không hợp lệ."
RESULT_CONFLICT = "Kết quả đã thay đổi. Vui lòng tải lại danh sách trước khi lưu."
TEACHER_BOOKING_FIELDS = ("id", "date", "start", "end", "student", "program", "note", "status", "teacherResult")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/booking.js": ("booking.js", "text/javascript; charset=utf-8"),
    "/vuihoc-logo.png": ("vuihoc-logo.png", "image/png"),
    "/roboto-slab.woff2": ("roboto-slab.woff2", "font/woff2"),
    "/roboto-slab-license.txt": ("roboto-slab-license.txt", "text/plain; charset=utf-8"),
}


def normalize_code(code):
    return re.sub(r"\s+", "", code).casefold()


def code_key(code):
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


def valid_code(code):
    return isinstance(code, str) and len(code) <= 128 and "\0" not in code and bool(normalize_code(code))


def ctv_account(code):
    return code_key("operations\0" + code)

def assigned_demo_teacher(booking, identity):
    teacher = booking.get("assignedTeacher")
    if isinstance(teacher, dict) and booking.get("status") != "cancelled" and normalize_code(teacher["code"]) == identity:
        return teacher
    return None

def operations_admin():
    code = SUPABASE_ADMIN_CODE if SUPABASE else CODES["operations"]
    return code_key(code) if code else None


def read_schedule():
    try:
        return json.loads(SCHEDULE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def bookings_in_slot(db, slot):
    rows = db.execute(
        "SELECT payload FROM bookings WHERE day = ? AND teacher = 'VN' AND starts = ? AND ends = ?",
        (slot["date"], slot["start"], slot["end"]),
    )
    return sum(json.loads(payload)["status"] != "cancelled" for (payload,) in rows)


def registered_teachers(slot):
    return slot["registered"] if "registered" in slot else len(slot["teachers"])


def remaining_places(db, slot):
    return max(0, registered_teachers(slot) - 1 - bookings_in_slot(db, slot))


def assigned_teachers_in_overlapping_slots(db, booking):
    rows = db.execute(
        "SELECT payload FROM bookings WHERE day = ? AND starts < ? AND ends > ? AND id <> ?",
        (booking["date"], booking["end"], booking["start"], booking["id"]),
    )
    return {entry["assignedTeacher"]["code"] for (payload,) in rows
            if (entry := json.loads(payload))["status"] != "cancelled"
            and isinstance(entry.get("assignedTeacher"), dict)}


def log_teacher_assignment(booking, previous, teacher, actor, cancelled=False):
    previous = previous if isinstance(previous, dict) else {}
    teacher = teacher or {}
    if previous.get("code") == teacher.get("code"):
        return
    if cancelled:
        action = "cancelled"
    elif not previous:
        action = "assigned"
    elif not teacher:
        action = "unassigned"
    else:
        action = "reassigned"
    booking.setdefault("assignmentHistory", []).append({
        "action": action, "changedAt": datetime.now(VN).isoformat(), "actorCode": actor,
        "previousTeacher": previous.get("name"), "teacher": teacher.get("name"),
    })


def record_local_status(booking, status, handled_at, cancel_reason=None, *, actor_code, actor_role):
    previous = booking["status"]
    history = booking.setdefault("statusHistory", [])
    if not history and booking.get("handledAt"):
        event = dict(previousStatus="new", status=previous, handledAt=booking["handledAt"])
        if booking.get("cancelReason"):
            event["cancelReason"] = booking["cancelReason"]
        history.append(event)
    booking.update(status=status, handledAt=handled_at)
    event = dict(previousStatus=previous, status=status, handledAt=handled_at,
                 actorCode=actor_code, actorRole=actor_role)
    if status == "cancelled":
        booking["cancelReason"] = cancel_reason
        event["cancelReason"] = cancel_reason
    else:
        booking.pop("cancelReason", None)
    history.append(event)


def sanitize_local_status_history(booking, audit=False):
    if "statusHistory" in booking:
        hidden = {"actorCode"} if audit else {"actorCode", "actorRole"}
        booking["statusHistory"] = [{key: value for key, value in event.items() if key not in hidden}
                                    for event in booking["statusHistory"]]


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "dist"), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def reply(self, status, data, cookie=None):
        headers = (("Set-Cookie", cookie),) if cookie else ()
        self.reply_bytes(status, json.dumps(data, ensure_ascii=False).encode(),
                         "application/json; charset=utf-8", headers)

    def reply_bytes(self, status, body, content_type, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def session_token(self):
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            return cookies["booking_session"].value if "booking_session" in cookies else ""
        except CookieError:
            return ""

    def session(self):
        with SESSION_LOCK:
            session = SESSIONS.get(self.session_token())
            return session if session and session[1] > time.monotonic() else None

    def session_cookie(self, token, age):
        secure = "; Secure" if HOSTED else ""
        return f"booking_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}"

    def create_session(self, role, account):
        token = secrets.token_urlsafe(32)
        with SESSION_LOCK:
            now = time.monotonic()
            for old in [key for key, session in SESSIONS.items() if session[1] <= now]:
                del SESSIONS[old]
            SESSIONS.pop(self.session_token(), None)
            SESSIONS[token] = (role, now + SESSION_AGE, account)
        return token

    def clear_session(self):
        with SESSION_LOCK:
            SESSIONS.pop(self.session_token(), None)

    def database_error(self, error):
        if isinstance(error, SupabaseError):
            if error.code == "42501":
                return self.reply(403, {"error": "Bạn không có quyền thực hiện thao tác này."})
            if error.code == "P4001":
                return self.reply(409, {"error": "Ca này đã hết chỗ nên chưa thể mở lại lịch đã hủy."})
            if error.code == "P4002":
                return self.reply(409, {"error": "Giáo viên đã được phân lịch trùng giờ. Vui lòng chọn người khác."})
            if error.code == "P4003":
                return self.reply(409, {"error": "Lịch đã hủy. Mở lại lịch trước khi phân công."})
            if error.code == "P4004":
                return self.reply(400, {"error": "Giáo viên chưa đăng ký ca này."})
            if error.code == "P4005":
                return self.reply(409, {"error": RESULT_CONFLICT})
            self.log_error("%s", error)
        return self.reply(503, {"error": "Cơ sở dữ liệu chưa phản hồi. Vui lòng thử lại."})

    def do_GET(self):
        try:
            self.get()
        except (sqlite3.Error, SupabaseError) as error:
            self.database_error(error)

    def get(self):
        path = urlsplit(self.path).path
        if path == "/api/session":
            session = self.session()
            return self.reply(200, {"role": session[0] if session else None,
                                    "canIssueCodes": bool(session and session[2] == operations_admin())})

        if path == "/api/teacher/updates":
            session = self.session()
            if not session or session[0] != "teacher":
                return self.reply(403 if session else 401, {"error": "Bạn không có quyền xem cập nhật lịch giáo viên."})
            key = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
            if not SUPABASE or not key.startswith("sb_publishable_"):
                return self.reply(200, None)
            topic = SUPABASE.call("teacher_update_topic", p_actor=session[2])
            if not topic:
                return self.reply(200, None)
            return self.reply(200, {"origin": SUPABASE.origin, "key": key, "topic": topic})
        if path in {"/api/slots", "/api/operations/slots"}:
            operations = path == "/api/operations/slots"
            expected = "operations" if operations else "sale"
            session = self.session()
            if not session or session[0] != expected:
                return self.reply(403 if session else 401, {"error": "Bạn không có quyền xem khung giờ đặt lịch."})
            if SUPABASE:
                try:
                    action = "operations_slots" if operations else "list_slots"
                    return self.reply(200, SUPABASE.call(action, p_actor=session[2]))
                except SupabaseError as error:
                    if operations and error.code == "PGRST202":
                        return self.reply(503, {"error": "Cần chạy SQL 20261205000004_ctv_slot_capacity.sql trong Supabase để mở lịch giáo viên."})
                    raise
            now = datetime.now(VN)
            slots = []
            with closing(sqlite3.connect(DB)) as db:
                for slot in read_schedule():
                    if slot["date"] < now.date().isoformat():
                        continue
                    starts_at = datetime.fromisoformat(slot["date"]).replace(tzinfo=VN) + timedelta(minutes=slot["start"])
                    registered = registered_teachers(slot)
                    closed = starts_at <= now
                    capacity = max(0, registered - 1)
                    booked = bookings_in_slot(db, slot) if operations or not closed else 0
                    entry = dict(date=slot["date"], start=slot["start"], end=slot["end"],
                                 registered=registered, remaining=0 if closed else max(0, capacity - booked))
                    if operations:
                        entry.update(capacity=capacity, booked=booked, closed=closed)
                    slots.append(entry)
            return self.reply(200, slots)
        if path == "/api/bookings":
            session = self.session()
            if not session:
                return self.reply(401, {"error": "Vui lòng đăng nhập."})
            return self.reply(200, self.booking_records(session))
        if path not in ASSETS:
            return self.send_error(404)
        super().do_GET()

    def booking_records(self, session):
        if SUPABASE:
            return SUPABASE.call("list", p_actor=session[2])
        with closing(sqlite3.connect(DB)) as db:
            rows = db.execute("SELECT payload FROM bookings ORDER BY rowid").fetchall()
        bookings = []
        for (payload,) in rows:
            booking = json.loads(payload)
            if session[0] == "teacher":
                if assigned_demo_teacher(booking, session[2]):
                    bookings.append({key: booking[key] for key in TEACHER_BOOKING_FIELDS if key in booking})
                continue
            owner = booking.pop("owner", code_key(CODES["sale"]))
            booking.pop("assignmentHistory", None)
            booking.pop("teacherResultBy", None)
            sanitize_local_status_history(booking, audit=session[0] == "operations")
            if session[0] == "sale":
                booking.pop("assignedTeacher", None)
                if session[2] != owner:
                    booking = {field: booking[field] for field in ("date", "start", "end", "teacher")}
                    booking["occupied"] = True
            bookings.append(booking)
        return bookings

    def do_HEAD(self):
        if urlsplit(self.path).path not in ASSETS:
            return self.send_error(404)
        super().do_HEAD()

    def do_POST(self):
        try:
            self.post()
        except (sqlite3.Error, SupabaseError) as error:
            self.database_error(error)

    def post(self):
        path = urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            max_length = 8192 if path == "/api/bookings/teacher-result" else 4096
            if not 0 < length <= max_length or self.headers.get_content_type() != "application/json":
                raise ValueError()
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            return self.reply(400, {"error": "Dữ liệu không hợp lệ."})

        if path == "/api/login":
            code = body.get("code")
            login_role = body.get("role")
            if login_role not in ("sale", "operations", "teacher") or not valid_code(code):
                return self.reply(403, {"error": LOGIN_ERROR})
            normalized = normalize_code(code)
            if login_role == "operations":
                if not normalized.endswith(CTV_SUFFIX) or normalized == CTV_SUFFIX:
                    return self.reply(403, {"error": LOGIN_ERROR})
                normalized = normalized.removesuffix(CTV_SUFFIX)
            if login_role == "teacher":
                if not normalized.endswith(TEACHER_SUFFIX) or normalized == TEACHER_SUFFIX:
                    return self.reply(403, {"error": LOGIN_ERROR})
                return self.login_teacher(normalized.removesuffix(TEACHER_SUFFIX))
            account = code_key(normalized)
            if SUPABASE:
                if login_role == "operations":
                    account = SUPABASE.call("login_ctv", p_existing=account, p_account=ctv_account(normalized))
                    accepted = bool(account)
                else:
                    accepted = SUPABASE.call("login", p_code=account, p_role=login_role)
            else:
                with closing(sqlite3.connect(DB)) as db, db:
                    if login_role == "operations":
                        legacy = db.execute("SELECT 1 FROM accounts WHERE code = ? AND role = 'operations'", (account,)).fetchone()
                        if not legacy:
                            account = ctv_account(normalized)
                    if login_role == "sale":
                        db.execute("INSERT OR IGNORE INTO accounts (code, role) VALUES (?, 'sale')", (account,))
                    else:
                        db.execute("INSERT OR IGNORE INTO accounts (code, role) VALUES (?, 'operations')", (account,))
                    row = db.execute("SELECT role FROM accounts WHERE code = ?", (account,)).fetchone()
                accepted = row is not None and row[0] == login_role
            if not accepted:
                return self.reply(403, {"error": LOGIN_ERROR})
            token = self.create_session(login_role, account)
            return self.reply(200, {"role": login_role, "canIssueCodes": account == operations_admin()},
                              self.session_cookie(token, SESSION_AGE))
        if path == "/api/logout":
            self.clear_session()
            return self.reply(200, {}, self.session_cookie("", 0))
        if path == "/api/operations/codes":
            session = self.session()
            admin = operations_admin()
            if not session or not admin or not hmac.compare_digest(session[2], admin):
                return self.reply(403, {"error": "Bạn không có quyền cấp Namecode CTV."})
            code = body.get("code")
            if not valid_code(code) or len(code.strip()) + len(CTV_SUFFIX) > 128:
                return self.reply(400, {"error": "Vui lòng nhập Namecode riêng cho CTV."})
            if SUPABASE:
                inserted = SUPABASE.call("issue_code", p_admin=session[2], p_code=code_key(code))
            else:
                with closing(sqlite3.connect(DB)) as db, db:
                    inserted = db.execute(
                        "INSERT OR IGNORE INTO accounts (code, role) VALUES (?, 'operations')", (code_key(code),)
                    ).rowcount
            if not inserted:
                return self.reply(409, {"error": "Namecode này đã được sử dụng. Hãy chọn mã khác."})
            return self.reply(201, {})
        if path in {"/api/bookings", "/api/bookings/status", "/api/bookings/cancel", "/api/bookings/assignment",
                    "/api/operations/teacher-options", "/api/operations/bookings/export",
                    "/api/bookings/teacher-result"}:
            session = self.session()
            if not session:
                return self.reply(401, {"error": "Vui lòng đăng nhập."})
            expected = {"/api/bookings": "sale", "/api/bookings/cancel": "sale",
                        "/api/bookings/teacher-result": "teacher"}.get(path, "operations")
            if session[0] != expected:
                return self.reply(403, {"error": "Bạn không có quyền thực hiện thao tác này."})
            if path == "/api/bookings":
                return self.create_booking(body, session[2])
            if path in {"/api/bookings/status", "/api/bookings/cancel"}:
                return self.update_status(body, session[2], session[0])
            if path == "/api/bookings/teacher-result":
                return self.submit_teacher_result(body, session[2])
            if path == "/api/operations/bookings/export":
                return self.export_bookings(body, session)
            return self.booking_assignment(body, session[2], options_only=path == "/api/operations/teacher-options")
        return self.reply(404, {"error": "Không tìm thấy."})

    def login_teacher(self, identity):
        if SUPABASE:
            account = code_key("teacher\0" + identity)
            accepted = SUPABASE.call("login_teacher", p_actor=account, p_teacher=identity)
        else:
            account = identity
            accepted = any(normalize_code(teacher["code"]) == identity
                           for slot in read_schedule() for teacher in slot.get("roster", []))
        if not accepted:
            return self.reply(403, {"error": LOGIN_ERROR})
        token = self.create_session("teacher", account)
        return self.reply(200, {"role": "teacher", "canIssueCodes": False},
                          self.session_cookie(token, SESSION_AGE))

    def submit_teacher_result(self, body, account):
        booking_id, result, expected = body.get("id"), body.get("result"), body.get("expected")
        if not isinstance(booking_id, str) or not 0 < len(booking_id) <= 100 or "\0" in booking_id:
            return self.reply(400, {"error": "Mã lịch không hợp lệ."})
        if not isinstance(result, str) or not 0 < len(result.strip()) <= 1200 or "\0" in result:
            return self.reply(400, {"error": "Vui lòng nhập kết quả phỏng vấn, tối đa 1.200 ký tự."})
        if expected is not None and (not isinstance(expected, str) or len(expected) > 64 or "\0" in expected):
            return self.reply(400, {"error": "Thông tin phiên bản kết quả không hợp lệ."})
        result = result.strip()

        if SUPABASE:
            updated = SUPABASE.call("submit_teacher_result", p_actor=account, p_id=booking_id,
                                    p_result=result, p_expected=expected)
        else:
            updated = self.store_local_teacher_result(booking_id, result, expected, account)
            if updated is False:
                return self.reply(409, {"error": RESULT_CONFLICT})
        if updated is None:
            return self.reply(404, {"error": "Lịch này không còn được phân cho bạn."})
        return self.reply(200, updated)

    def store_local_teacher_result(self, booking_id, result, expected, identity):
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            booking = json.loads(row[0]) if row else None
            teacher = assigned_demo_teacher(booking, identity) if booking else None
            if not teacher:
                return None
            current = booking.get("teacherResult") or {}
            previous = booking["status"]
            if (previous == "result_ready" and booking.get("teacherResultBy") == identity
                    and current.get("text") == result):
                return {"status": previous, "teacherResult": current}
            if current.get("submittedAt") != expected:
                return False

            submitted = datetime.now(VN).isoformat()
            saved = {"text": result, "teacherName": teacher["name"], "submittedAt": submitted}
            booking.update(teacherResult=saved, teacherResultBy=identity)
            if previous != "result_ready":
                record_local_status(booking, "result_ready", submitted,
                                    actor_code=code_key("teacher\0" + identity), actor_role="teacher")
            db.execute("UPDATE bookings SET payload = ? WHERE id = ?", (json.dumps(booking), booking_id))
            return {"status": booking["status"], "teacherResult": saved}

    def export_bookings(self, body, session):
        query = body.get("query", "")
        status = body.get("status", "")
        if (not isinstance(query, str) or len(query) > 300 or not isinstance(status, str)
                or (status and status not in STATUS_LABELS)):
            return self.reply(400, {"error": "Bộ lọc xuất Excel không hợp lệ."})
        workbook = export_interviews(self.booking_records(session), status, query.strip())
        if workbook is None:
            return self.reply(409, {"error": "Không có lịch phù hợp để xuất Excel."})
        filename = f"danh-sach-phong-van-{datetime.now(VN):%Y-%m-%d}.xlsx"
        return self.reply_bytes(200, workbook, XLSX_CONTENT_TYPE,
                                (("Content-Disposition", f'attachment; filename="{filename}"'),))

    def create_booking(self, body, account):
        try:
            student, phone, note = (body[field].strip() for field in ("student", "phone", "note"))
            date = datetime.strptime(body["date"], "%Y-%m-%d").date()
            start, duration = body["start"], body["duration"]
            if not 0 < len(note) <= 500:
                return self.reply(400, {"error": "Vui lòng nhập ghi chú, tối đa 500 ký tự."})
            if (not 0 < len(student) <= 100 or
                    not re.fullmatch(r"(?:0|\+84)[0-9]{9}", phone) or
                    body["program"] != "Tiếng Anh SGK" or body["teacher"] != "VN" or
                    type(start) is not int or type(duration) is not int or
                    not 0 <= start < start + duration < 1440):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            return self.reply(400, {"error": "Thông tin học sinh hoặc khung giờ không hợp lệ."})

        starts_at = datetime.combine(date, datetime.min.time(), VN) + timedelta(minutes=start)
        expired = {"error": "Đã quá giờ ca này. Vui lòng chọn ca khác.", "code": "slot_started"}
        if starts_at <= datetime.now(VN):
            return self.reply(409, expired)

        booking = dict(id=secrets.token_urlsafe(12), student=student, phone=phone, note=note,
                       date=date.isoformat(), start=start, end=start + duration, duration=duration,
                       program=body["program"], teacher=body["teacher"], status="new")
        if SUPABASE:
            created = SUPABASE.call("create", p_actor=account, p_booking=booking)
            if not created:
                if starts_at <= datetime.now(VN):
                    return self.reply(409, expired)
                return self.reply(409, {"error": "Khung giờ này không còn giáo viên trống. Hãy chọn giờ khác."})
            return self.reply(201, created)
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            slot = next((slot for slot in read_schedule() if
                         (slot["date"], slot["start"], slot["end"]) == (booking["date"], start, booking["end"])), None)
            now = datetime.now(VN)
            if starts_at <= now:
                return self.reply(409, expired)
            available = slot is not None and remaining_places(db, slot) > 0
            if available:
                booking["createdAt"] = now.isoformat()
                db.execute("INSERT INTO bookings VALUES (?, ?, ?, ?, ?, ?)",
                           (booking["id"], booking["date"], booking["teacher"], start, booking["end"],
                            json.dumps(dict(booking, owner=account))))
        if not available:
            return self.reply(409, {"error": "Khung giờ này không còn giáo viên trống. Hãy chọn giờ khác."})
        return self.reply(201, booking)

    def booking_assignment(self, body, account, options_only):
        booking_id = body.get("id")
        teacher_code = body.get("teacherCode")
        if not isinstance(booking_id, str) or not 0 < len(booking_id) <= 100:
            return self.reply(400, {"error": "Mã lịch không hợp lệ."})
        if not options_only:
            if "teacherCode" not in body:
                return self.reply(400, {"error": "Vui lòng gửi mã giáo viên hoặc yêu cầu bỏ phân công."})
            if teacher_code is not None:
                if not isinstance(teacher_code, str) or not 0 < len(teacher_code.strip()) <= 100:
                    return self.reply(400, {"error": "Mã giáo viên không hợp lệ."})
                teacher_code = teacher_code.strip()

        if SUPABASE:
            action = "assignment_options" if options_only else "assign_teacher"
            args = {"p_actor": account, "p_id": booking_id}
            if not options_only:
                args["p_teacher"] = teacher_code
            result = SUPABASE.call(action, **args)
            if result is None:
                return self.reply(404, {"error": "Không tìm thấy lịch này."})
            return self.reply(200, result)

        with closing(sqlite3.connect(DB)) as db, db:
            if not options_only:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not row:
                return self.reply(404, {"error": "Không tìm thấy lịch này."})
            booking = json.loads(row[0])
            current = booking.get("assignedTeacher")
            if not isinstance(current, dict):
                current = None
            cancelled = booking["status"] == "cancelled"
            slot = next((s for s in read_schedule() if (s["date"], s["start"], s["end"]) ==
                         (booking["date"], booking["start"], booking["end"])), None)
            registered = slot.get("roster", []) if slot else []
            busy = assigned_teachers_in_overlapping_slots(db, booking)
            if options_only:
                return self.reply(200, {
                    "cancelled": cancelled, "assignedCode": current["code"] if current else None,
                    "history": [{k: v for k, v in event.items() if k != "actorCode"}
                                for event in reversed(booking.get("assignmentHistory", []))],
                    "teachers": [dict(teacher, available=teacher["code"] not in busy) for teacher in registered],
                })

            if cancelled:
                return self.reply(409, {"error": "Lịch đã hủy. Mở lại lịch trước khi phân công."})
            teacher = next((t for t in registered if t["code"] == teacher_code), None)
            if teacher_code is not None and teacher is None:
                return self.reply(400, {"error": "Giáo viên chưa đăng ký ca này."})
            if teacher_code in busy:
                return self.reply(409, {"error": "Giáo viên đã được phân lịch trùng giờ. Vui lòng chọn người khác."})
            log_teacher_assignment(booking, current, teacher, account)
            if teacher:
                booking["assignedTeacher"] = teacher
            else:
                booking.pop("assignedTeacher", None)
            db.execute("UPDATE bookings SET payload = ? WHERE id = ?", (json.dumps(booking), booking_id))
        return self.reply(200, {"assignedTeacher": teacher})

    def update_status(self, body, account, role):
        sale = role == "sale"
        status = "cancelled" if sale else body.get("status")
        booking_id = body.get("id")
        if (not isinstance(status, str) or status not in STATUSES
                or not isinstance(booking_id, str) or not 0 < len(booking_id) <= 100 or "\0" in booking_id):
            return self.reply(400, {"error": "Trạng thái hoặc mã lịch không hợp lệ."})
        reason = body.get("cancelReason")
        if status == "cancelled" and (not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500 or "\0" in reason):
            return self.reply(400, {"error": "Vui lòng nhập lý do hủy, tối đa 500 ký tự."})
        reason = reason.strip() if status == "cancelled" else None
        if SUPABASE:
            if sale:
                cancelled = SUPABASE.call("cancel_sale", p_actor=account, p_id=booking_id, p_reason=reason)
                if cancelled is None:
                    return self.reply(404, {"error": "Không tìm thấy lịch này."})
                return self.reply(200, cancelled)
            updated = SUPABASE.call("update_status", p_actor=account, p_id=booking_id,
                                    p_status=status, p_reason=reason)
            if not updated:
                existing = next((booking for booking in SUPABASE.call("list", p_actor=account)
                                 if booking["id"] == booking_id), None)
                if existing is not None:
                    if "statusHistory" not in existing:
                        return self.reply(409, {"error": "Supabase chưa bật cập nhật lại trạng thái. Cần chạy SQL 20261205000003_ctv_status_and_required_note.sql."})
                    return self.reply(409, {"error": "Lịch vẫn tồn tại nhưng chưa cập nhật được. Hãy tải lại danh sách và thử lại."})
                return self.reply(404, {"error": "Không tìm thấy lịch này."})
            return self.reply(200, updated)
        updated = None
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if row:
                booking = json.loads(row[0])
                if sale and booking.get("owner", code_key(CODES["sale"])) != account:
                    return self.reply(404, {"error": "Không tìm thấy lịch này."})
                previous = booking["status"]
                if previous != status:
                    if previous == "cancelled":
                        begins_at = datetime.fromisoformat(booking["date"]).replace(tzinfo=VN) + timedelta(minutes=booking["start"])
                        slot = next((slot for slot in read_schedule() if
                                     (slot["date"], slot["start"], slot["end"]) ==
                                     (booking["date"], booking["start"], booking["end"])), None)
                        if begins_at > datetime.now(VN) and slot and remaining_places(db, slot) == 0:
                            return self.reply(409, {"error": "Ca này đã hết chỗ nên chưa thể mở lại lịch đã hủy."})
                    record_local_status(booking, status, datetime.now(VN).isoformat(), reason,
                                        actor_code=account, actor_role=role)
                    if status == "cancelled":
                        previous_teacher = booking.pop("assignedTeacher", None)
                        log_teacher_assignment(booking, previous_teacher, None, account, cancelled=True)
                    db.execute("UPDATE bookings SET payload = ? WHERE id = ?", (json.dumps(booking), booking_id))
                sanitize_local_status_history(booking, audit=not sale)
                updated = {key: value for key, value in booking.items()
                           if key not in {"owner", "assignedTeacher", "assignmentHistory", "teacherResultBy"}}
        if not updated:
            return self.reply(404, {"error": "Không tìm thấy lịch này."})
        return self.reply(200, updated)


def initialize_database():
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS bookings (
            id TEXT PRIMARY KEY, day TEXT NOT NULL, teacher TEXT NOT NULL,
            starts INTEGER NOT NULL, ends INTEGER NOT NULL, payload TEXT NOT NULL
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS accounts (code TEXT PRIMARY KEY, role TEXT NOT NULL)")
        db.executemany("INSERT INTO accounts (code, role) VALUES (?, ?) ON CONFLICT(code) DO UPDATE SET role=excluded.role",
                       ((code_key(code), role) for role, code in CODES.items()))


if __name__ == "__main__":
    try:
        SUPABASE = SupabaseDB.from_environment()
        if HOSTED and not SUPABASE:
            raise ValueError("Configure Supabase before starting the hosted server.")
        if SUPABASE:
            if SUPABASE_ADMIN_CODE:
                if normalize_code(SUPABASE_ADMIN_CODE) == "ctv-demo" or len(SUPABASE_ADMIN_CODE) > 123:
                    raise ValueError("Choose a private CTV administrator Namecode of at most 123 characters.")
                SUPABASE.call("init_admin", p_code=operations_admin())
            else:
                SUPABASE.call("login", p_code="0" * 64, p_role="operations")
        else:
            normalized_codes = {normalize_code(code) for code in CODES.values()}
            if len(normalized_codes) != 2 or "" in normalized_codes:
                raise ValueError("Configure two distinct, non-empty Namecodes.")
            initialize_database()
    except (ValueError, SupabaseError) as error:
        raise SystemExit(str(error)) from None
    port = int(os.environ.get("BOOKING_PORT") or os.environ.get("PORT") or "8765")
    database = "Supabase" if SUPABASE else "SQLite"
    print(f"Booking app: http://{HOST}:{port}/ ({database})", flush=True)
    ThreadingHTTPServer((HOST, port), Handler).serve_forever()
