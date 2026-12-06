import json
import tempfile
import threading
import unittest
from datetime import datetime, time, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from openpyxl import load_workbook

import server


class QuietHandler(server.Handler):
    def log_message(self, *_args):
        pass


class BookingFlow(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(server, DB=folder / "bookings.db", SCHEDULE=folder / "slots.json",
                                         SUPABASE=None, SESSIONS={}))
        self.day = (datetime.now(server.VN).date() + timedelta(days=1)).isoformat()
        server.SCHEDULE.write_text(json.dumps([dict(date=self.day, start=1140, end=1160, registered=2)]))
        server.initialize_database()
        self.http = self.enterContext(server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.http.shutdown)
        self.sale = self.login("Review", "sale")
        self.ctv = self.login("Reviewctvvh", "operations")

    def request(self, path, data=None, cookie="", *, binary=False):
        request = Request(f"http://127.0.0.1:{self.http.server_port}/api/{path}",
                          None if data is None else json.dumps(data).encode(),
                          {"Content-Type": "application/json", "Cookie": cookie})
        try:
            reply = urlopen(request, timeout=5)
        except HTTPError as error:
            reply = error
        with reply:
            data = reply.read() if binary else json.load(reply)
            return reply.status, data, reply.headers.get("Set-Cookie", "").split(";")[0]

    def login(self, code, role):
        status, data, cookie = self.request("login", dict(code=code, role=role))
        self.assertEqual((status, data["role"]), (200, role))
        return cookie

    def book(self, note):
        return self.request("bookings", dict(student="Test", phone="0912345678", note=note,
                            date=self.day, start=1140, duration=20,
                            program="Tiếng Anh SGK", teacher="VN"), self.sale)

    def update(self, booking, status, reason="", cookie=None):
        return self.request("bookings/status", dict(id=booking["id"], status=status, cancelReason=reason),
                            self.ctv if cookie is None else cookie)

    def test_ctv_suffix_and_sale_are_separate(self):
        rejected = (403, {"error": "Thông tin đăng nhập không hợp lệ."}, "")
        self.assertEqual(self.request("login", dict(code="Review", role="operations")), rejected)
        self.assertEqual(self.request("login", dict(code="", role="sale")), rejected)
        self.assertEqual(self.request("login", dict(code=server.CODES["operations"], role="sale")), rejected)
        self.assertEqual(self.request("slots", cookie=self.ctv)[0], 403)

    def test_sale_can_cancel_own_booking_with_ctv_audit_and_slot_release(self):
        roster = [dict(code="TestGV", name="Giáo viên thử")]
        server.SCHEDULE.write_text(json.dumps([dict(
            date=self.day, start=1140, end=1160, registered=2, roster=roster
        )]))
        stranger = self.login("OtherSale", "sale")
        teacher = self.login("TestGV_gvvh", "teacher")
        _, booking, _ = self.book("Lịch cần hủy")
        self.assertEqual(self.update(booking, "confirmed")[0], 200)
        booking_id = booking["id"]
        self.assertEqual(self.request("bookings/assignment", dict(id=booking_id, teacherCode="TestGV"), self.ctv)[0], 200)
        route = "bookings/cancel"
        cancellation = dict(id=booking_id, cancelReason="Gia đình đổi lịch.")
        self.assertEqual(self.request(route, cancellation)[0], 401)
        self.assertEqual(self.request(route, cancellation, stranger)[0], 404)
        self.assertEqual(self.request(route, cancellation, teacher)[0], 403)
        self.assertEqual(self.request(route, cancellation | {"cancelReason": "  "}, self.sale)[0], 400)
        self.assertEqual(self.update(booking, "false", cookie=self.sale)[0], 403)
        self.assertEqual(self.request("slots", cookie=self.sale)[1][0]["remaining"], 0)

        status, saved, _ = self.request(route, cancellation, self.sale)
        self.assertEqual((status, saved["status"]), (200, "cancelled"))
        self.assertEqual(self.request(route, cancellation | {"cancelReason": "Retry"}, self.sale)[1], saved)
        self.assertNotIn("actorRole", saved["statusHistory"][-1])
        reviewed = self.request("bookings", cookie=self.ctv)[1][0]
        self.assertEqual([event["status"] for event in reviewed["statusHistory"]], ["confirmed", "cancelled"])
        event = reviewed["statusHistory"][-1]
        self.assertEqual((event["actorRole"], event["previousStatus"], event["cancelReason"], event["handledAt"]),
                         ("sale", "confirmed", cancellation["cancelReason"], saved["handledAt"]))
        self.assertNotIn("actorCode", event)
        self.assertNotIn("assignedTeacher", reviewed)
        self.assertEqual(self.request("operations/teacher-options", dict(id=booking_id), self.ctv)[1]["history"][0]["action"],
                         "cancelled")
        self.assertEqual(self.request("bookings", cookie=teacher)[1], [])
        self.assertEqual(self.request("slots", cookie=self.sale)[1][0]["remaining"], 1)

    def test_teacher_results_are_scoped_and_reach_the_booking_owner(self):
        roster = [dict(code="LinhNDK", name="Linh"), dict(code="MaiTH", name="Mai")]
        server.SCHEDULE.write_text(json.dumps([dict(
            date=self.day, start=1140, end=1160, registered=3, roster=roster
        )]))
        stranger = self.login("OtherSale", "sale")
        teacher = self.login("linhNDK_GVVH", "teacher")
        other_teacher = self.login("MaiTH_gvvh", "teacher")
        self.assertEqual(self.request("teacher/updates")[0], 401)
        self.assertEqual(self.request("teacher/updates", cookie=self.ctv)[0], 403)
        self.assertIsNone(self.request("teacher/updates", cookie=teacher)[1])
        self.assertEqual(self.request("login", dict(code="Unknown_gvvh", role="teacher"))[0], 403)
        self.assertEqual(self.request("login", dict(code="LinhNDK", role="teacher"))[0], 403)
        _, booking, _ = self.book("Teacher result")
        booking_id = booking["id"]
        assignment = "bookings/assignment"
        result_route = "bookings/teacher-result"
        submitted = dict(id=booking_id, result="Đề xuất học lớp phù hợp.")
        self.assertEqual(self.request(result_route, submitted, teacher)[0], 404)
        self.assertEqual(self.request(assignment, dict(id=booking_id, teacherCode="LinhNDK"), self.ctv)[0], 200)
        self.assertEqual(self.request("bookings", cookie=other_teacher)[1], [])
        visible = self.request("bookings", cookie=teacher)[1]
        self.assertEqual([row["id"] for row in visible], [booking_id])
        self.assertNotIn("phone", visible[0])
        self.assertEqual(self.request("operations/slots", cookie=teacher)[0], 403)
        self.assertEqual(self.request(result_route, submitted, other_teacher)[0], 404)
        self.assertEqual(self.request(result_route, submitted, self.ctv)[0], 403)
        self.assertEqual(self.request(result_route, submitted, self.sale)[0], 403)
        self.assertEqual(self.request(result_route, submitted | {"result": "   "}, teacher)[0], 400)

        status, saved, _ = self.request(result_route, submitted, teacher)
        self.assertEqual(status, 200)
        self.assertEqual(saved["status"], "result_ready")
        self.assertEqual(saved["teacherResult"]["teacherName"], "Linh")
        self.assertEqual(self.request(result_route, submitted, teacher)[1], saved)
        self.assertEqual(self.request(result_route, submitted | {"result": "Nội dung cũ"}, teacher)[0], 409)
        revision = saved["teacherResult"]["submittedAt"]
        new_result = submitted | {"result": "Đã bổ sung nhận xét.", "expected": revision}
        status, updated, _ = self.request(result_route, new_result, teacher)
        self.assertEqual(status, 200)
        for staff in (self.sale, self.ctv):
            case = self.request("bookings", cookie=staff)[1][0]
            self.assertEqual(case["teacherResult"], updated["teacherResult"])
            self.assertEqual([change["status"] for change in case["statusHistory"]], ["result_ready"])
            self.assertNotIn("teacherResultBy", case)
        self.assertNotIn("teacherResult", self.request("bookings", cookie=stranger)[1][0])
        self.assertEqual(self.request(assignment, dict(id=booking_id, teacherCode="MaiTH"), self.ctv)[0], 200)
        self.assertEqual(self.request("bookings", cookie=teacher)[1], [])
        self.assertEqual(self.request(result_route, new_result, teacher)[0], 404)
        self.assertEqual(self.update(booking, "cancelled", "Đổi lịch")[0], 200)
        self.assertEqual(self.request("bookings", cookie=other_teacher)[1], [])
        self.assertEqual(self.request(result_route, submitted, other_teacher)[0], 404)

    def test_note_required_and_full_slot(self):
        self.assertEqual(self.book(" \t ")[0], 400)
        self.assertEqual(self.book("Review note")[0], 201)
        self.assertEqual(self.book("Another note")[0], 409)

    def test_started_slot_returns_specific_conflict(self):
        self.day = (datetime.now(server.VN).date() - timedelta(days=1)).isoformat()
        server.SCHEDULE.write_text(json.dumps([dict(date=self.day, start=1140, end=1160, registered=2)]))

        status, error, _ = self.book("Review note")

        self.assertEqual((status, error["code"]), (409, "slot_started"))
        self.assertEqual(self.request("bookings", cookie=self.sale)[1], [])

    def test_ctv_capacity_view_counts_bookings_and_released_places(self):
        route = "operations/slots"
        self.assertEqual(self.request(route)[0], 401)
        self.assertEqual(self.request(route, cookie=self.sale)[0], 403)
        status, rows, _ = self.request(route, cookie=self.ctv)
        self.assertEqual(status, 200)
        slot = rows[0]
        self.assertEqual((slot["registered"], slot["capacity"], slot["booked"], slot["remaining"], slot["closed"]),
                         (2, 1, 0, 1, False))
        _, booking, _ = self.book("Review note")
        full = self.request(route, cookie=self.ctv)[1][0]
        self.assertEqual((full["booked"], full["remaining"]), (1, 0))
        self.assertEqual(self.update(booking, "cancelled", "Changed schedule")[0], 200)
        reopened = self.request(route, cookie=self.ctv)[1][0]
        self.assertEqual((reopened["booked"], reopened["remaining"]), (0, 1))

    def test_confirmed_to_false_and_followup_statuses(self):
        _, booking, _ = self.book("Review note")
        self.assertEqual(self.update(booking, "confirmed", cookie=self.sale)[0], 403)
        self.assertEqual(self.update(booking, "confirmed")[0], 200)
        first = self.request("bookings", cookie=self.sale)[1][0]["statusHistory"]
        self.assertEqual([event["status"] for event in first], ["confirmed"])
        self.assertEqual(self.update(booking, "false")[1]["status"], "false")
        self.assertEqual(self.update(booking, "cancelled")[0], 400)
        self.assertEqual(self.update(booking, "cancelled", "Changed schedule")[0], 200)
        self.assertEqual(self.update(booking, "result_ready")[0], 200)
        saved = self.request("bookings", cookie=self.sale)[1][0]
        self.assertEqual([event["status"] for event in saved["statusHistory"]],
                         ["confirmed", "false", "cancelled", "result_ready"])
        self.assertEqual(saved["statusHistory"][2]["cancelReason"], "Changed schedule")
        self.assertTrue(saved["createdAt"] and saved["handledAt"])
        masked = self.request("bookings", cookie=self.login("Another", "sale"))[1][0]
        self.assertTrue(masked["occupied"])
        self.assertNotIn("statusHistory", masked)

    def test_ctv_teacher_assignment_is_scoped_to_registered_teachers_and_time(self):
        roster = [dict(code="teacher1", name="Giáo viên 1"), dict(code="teacher2", name="Giáo viên 2")]
        server.SCHEDULE.write_text(json.dumps([
            dict(date=self.day, start=start, end=start + 20, registered=2, roster=roster)
            for start in (1140, 1150, 1160)
        ]))
        ids = []
        for start in (1140, 1150, 1160):
            status, booked, _ = self.request("bookings", dict(student="Test", phone="0912345678",
                note="Test assignment", date=self.day, start=start, duration=20,
                program="Tiếng Anh SGK", teacher="VN"), self.sale)
            self.assertEqual(status, 201)
            ids.append(booked["id"])

        first, overlap, adjacent = ids
        def assign(booking_id, teacher, cookie=None):
            return self.request("bookings/assignment", dict(id=booking_id, teacherCode=teacher),
                                self.ctv if cookie is None else cookie)

        def options(booking_id, cookie=None):
            return self.request("operations/teacher-options", dict(id=booking_id),
                                self.ctv if cookie is None else cookie)

        self.assertEqual(options(first, self.sale)[0], 403)
        self.assertEqual(assign(first, "teacher1", self.sale)[0], 403)
        self.assertEqual(assign(first, "unregistered")[0], 400)
        self.assertEqual(assign(first, "teacher1")[1]["assignedTeacher"], roster[0])
        self.assertEqual(assign(overlap, "teacher1")[0], 409)
        self.assertFalse(options(overlap)[1]["teachers"][0]["available"])
        self.assertEqual(assign(adjacent, "teacher1")[0], 200)
        self.assertEqual(self.request("bookings", cookie=self.ctv)[1][0]["assignedTeacher"], roster[0])
        self.assertNotIn("assignedTeacher", self.request("bookings", cookie=self.sale)[1][0])

        self.assertIsNone(assign(adjacent, None)[1]["assignedTeacher"])
        self.assertEqual(self.update(dict(id=first), "cancelled", "Test release")[0], 200)
        self.assertIsNone(options(first)[1]["assignedCode"])
        self.assertEqual(assign(first, "teacher1")[0], 409)
        self.assertEqual(assign(overlap, "teacher1")[0], 200)
        self.assertEqual(self.update(dict(id=first), "confirmed")[0], 200)
        self.assertIsNone(options(first)[1]["assignedCode"])
        self.assertEqual(assign(first, "teacher2")[0], 200)

    def test_teacher_assignment_history_is_complete_and_ctv_only(self):
        roster = [dict(code="teacher1", name="Giáo viên 1"), dict(code="teacher2", name="Giáo viên 2")]
        server.SCHEDULE.write_text(json.dumps([
            dict(date=self.day, start=1140, end=1160, registered=2, roster=roster)
        ]))
        status, booking, _ = self.book("Test assignment history")
        self.assertEqual(status, 201)

        for teacher in ("teacher1", "teacher1", "teacher2", None, "teacher1"):
            status, _, _ = self.request("bookings/assignment", dict(id=booking["id"], teacherCode=teacher), self.ctv)
            self.assertEqual(status, 200)
        self.assertEqual(self.update(booking, "cancelled", "Test")[0], 200)

        options = dict(id=booking["id"])
        status, saved, _ = self.request("operations/teacher-options", options, self.ctv)
        self.assertEqual(status, 200)
        self.assertEqual([event["action"] for event in saved["history"]],
                         ["cancelled", "assigned", "unassigned", "reassigned", "assigned"])
        changed = saved["history"][3]
        self.assertEqual((changed["previousTeacher"], changed["teacher"]), ("Giáo viên 1", "Giáo viên 2"))
        self.assertTrue(changed["changedAt"])
        self.assertNotIn("actorCode", changed)
        self.assertEqual(self.request("operations/teacher-options", options, self.sale)[0], 403)
        self.assertNotIn("assignmentHistory", self.request("bookings", cookie=self.sale)[1][0])

    def test_excel_export_is_ctv_only_and_preserves_filter_and_text(self):
        route = "operations/bookings/export"
        server.SCHEDULE.write_text(json.dumps([
            dict(date=self.day, start=1140, end=1160, registered=3,
                 roster=[dict(code="teacher1", name="Nguyễn Minh Anh")])
        ]))
        for name, phone in (("Nguyễn Dũng", "0912345678"), ("Đỗ An", "0987654321")):
            status, booking, _ = self.request("bookings", dict(student=name, phone=phone,
                note="=1+1", date=self.day, start=1140, duration=20,
                program="Tiếng Anh SGK", teacher="VN"), self.sale)
            self.assertEqual(status, 201)
            if name == "Nguyễn Dũng":
                self.assertEqual(self.update(booking, "confirmed")[0], 200)
                self.assertEqual(self.request("bookings/assignment", dict(id=booking["id"], teacherCode="teacher1"), self.ctv)[0], 200)

        self.assertEqual(self.request(route, {})[0], 401)
        self.assertEqual(self.request(route, {}, self.sale)[0], 403)
        self.assertEqual(self.request(route, dict(query="nguyen dung", status="new"), self.ctv)[0], 409)
        status, payload, _ = self.request(route, dict(query="nguyen dung", status="confirmed"), self.ctv, binary=True)
        self.assertEqual(status, 200)
        with BytesIO(payload) as stream:
            workbook = load_workbook(stream)
            self.addCleanup(workbook.close)
            sheet = workbook.active
            self.assertEqual(sheet.max_row, 2)
            self.assertEqual(sheet.freeze_panes, "A2")
            self.assertEqual(sheet.auto_filter.ref, "A1:J2")
            self.assertEqual(sheet["A2"].value, "Nguyễn Dũng")
            self.assertEqual(sheet["B2"].value, "0912345678")
            self.assertEqual(sheet["B2"].data_type, "s")
            self.assertEqual(sheet["C2"].value.date().isoformat(), self.day)
            self.assertEqual(sheet["D2"].value, time(19))
            self.assertEqual(sheet["G2"].value, "Nguyễn Minh Anh")
            self.assertEqual(sheet["I2"].value, "=1+1")
            self.assertEqual(sheet["I2"].data_type, "s")
        self.assertEqual(self.request(route, dict(query="0987 654 321"), self.ctv, binary=True)[0], 200)

    def test_old_supabase_function_reports_missing_migration(self):
        class OldDatabase:
            def call(self, action, **kwargs):
                if action == "update_status":
                    return None
                if action == "list":
                    return [dict(id="existing", status="confirmed")]
                raise AssertionError(action)
        with patch.object(server, "SUPABASE", OldDatabase()):
            status, detail, _ = self.update({"id": "existing"}, "false")
        self.assertEqual(status, 409)
        self.assertIn("20261205000003_ctv_status_and_required_note.sql", detail["error"])


if __name__ == "__main__":
    unittest.main()
