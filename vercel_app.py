import io
import json
import os
import time
from email.message import Message
from functools import cache
from http import HTTPStatus

from cryptography.fernet import Fernet, InvalidToken

import server
from supabase_db import SupabaseDB, SupabaseError


ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/booking.js": ("booking.js", "text/javascript; charset=utf-8"),
    "/vuihoc-logo.png": ("vuihoc-logo.png", "image/png"),
}


class Request(server.Handler):
    def __init__(self, environ, respond):
        self.path = environ["PATH_INFO"] or "/"
        self.headers = Message()
        self.headers["Content-Type"] = environ.get("CONTENT_TYPE") or "application/octet-stream"
        self.headers["Content-Length"] = environ.get("CONTENT_LENGTH") or "0"
        self.headers["Cookie"] = environ.get("HTTP_COOKIE", "")
        self.rfile = environ.get("wsgi.input", io.BytesIO())
        self.respond = respond
        self.body = b""

    def session(self):
        token = self.session_token()
        if not token or len(token) > 512:
            return None
        try:
            role, account = json.loads(cipher().decrypt(token.encode("ascii"), ttl=server.SESSION_AGE))
        except (InvalidToken, ValueError):
            return None
        return role, time.monotonic() + server.SESSION_AGE, account

    def create_session(self, role, account):
        return cipher().encrypt(json.dumps([role, account]).encode()).decode("ascii")

    def clear_session(self):
        # The browser deletes its encrypted session cookie at logout.
        pass

    def reply(self, status, data, cookie=None):
        self.body = json.dumps(data, ensure_ascii=False).encode()
        headers = [("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store")]
        if cookie:
            headers.append(("Set-Cookie", cookie))
        self.respond(f"{status} {HTTPStatus(status).phrase}", headers)

    def log_error(self, message, *args):
        print(message % args)


def cipher():
    return Fernet(os.environ["BOOKING_SESSION_KEY"].encode("ascii"))


@cache
def database():
    db = SupabaseDB.from_environment()
    if not db:
        raise ValueError("Missing Supabase configuration.")
    cipher()
    code = server.SUPABASE_ADMIN_CODE
    if code:
        if server.normalize_code(code) == "ctv-demo" or len(code) > 123:
            raise ValueError("Choose a private administrator Namecode.")
        db.call("init_admin", p_code=server.code_key(code))
    return db


def app(environ, respond):
    path = environ.get("PATH_INFO") or "/"
    method = environ["REQUEST_METHOD"]
    if path in ASSETS and method in ("GET", "HEAD"):
        filename, mime = ASSETS[path]
        body = (server.ROOT / "dist" / filename).read_bytes()
        respond("200 OK", [("Content-Type", mime), ("Cache-Control", "no-store"),
                           ("Content-Length", str(len(body)))])
        return [body if method == "GET" else b""]

    request = Request(environ, respond)
    if not path.startswith("/api/") or method not in ("GET", "POST"):
        request.reply(404, {"error": "Không tìm thấy."})
    else:
        try:
            server.SUPABASE = database()
        except (KeyError, ValueError):
            request.reply(503, {"error": "Website chưa được cấu hình."})
        except SupabaseError as error:
            request.database_error(error)
        else:
            server.HOSTED = True
            if method == "GET" and path in ("/api/session", "/api/slots", "/api/bookings", "/api/operations/slots"):
                request.do_GET()
            elif method == "POST":
                request.do_POST()
            else:
                request.reply(404, {"error": "Không tìm thấy."})
    return [request.body]
