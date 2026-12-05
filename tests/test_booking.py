import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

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

    def request(self, path, data=None, cookie=""):
        request = Request(f"http://127.0.0.1:{self.http.server_port}/api/{path}",
                          None if data is None else json.dumps(data).encode(),
                          {"Content-Type": "application/json", "Cookie": cookie})
        try:
            reply = urlopen(request, timeout=5)
        except HTTPError as error:
            reply = error
        with reply:
            return reply.status, json.load(reply), reply.headers.get("Set-Cookie", "").split(";")[0]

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
        self.assertEqual(self.request("login", dict(code="Review", role="operations"))[0], 400)
        self.assertEqual(self.request("slots", cookie=self.ctv)[0], 403)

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
