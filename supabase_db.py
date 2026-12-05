import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SupabaseError(Exception):
    def __init__(self, status=None, code=None):
        self.status = status
        self.code = code
        super().__init__(f"Supabase request failed (HTTP {status or 'unavailable'}, code {code or 'unknown'}).")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SupabaseDB:
    def __init__(self, url, key):
        origin = urlsplit(url)
        if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
                or origin.path not in ("", "/") or origin.query or origin.fragment):
            raise ValueError("SUPABASE_URL must be an HTTPS project origin.")
        self.origin = url.rstrip("/")
        self.headers = {"apikey": key, "Content-Type": "application/json", "Accept": "application/json"}
        if not key.startswith("sb_secret_"):
            self.headers["Authorization"] = "Bearer " + key
        self.opener = build_opener(NoRedirect())

    @classmethod
    def from_environment(cls):
        url = os.environ.get("SUPABASE_URL", "").strip()
        key = (os.environ.get("SUPABASE_SECRET_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
        if not url and not key:
            return None
        if not url or not key:
            raise ValueError("Configure both SUPABASE_URL and a server-side Supabase key.")
        return cls(url, key)

    def call(self, action, **args):
        request = Request(self.origin + "/rest/v1/rpc/booking_" + action,
                          data=json.dumps(args).encode(), headers=self.headers, method="POST")
        try:
            with self.opener.open(request, timeout=10) as response:
                payload = response.read()
                return json.loads(payload) if payload else None
        except HTTPError as error:
            with error:
                try:
                    code = json.load(error).get("code")
                except (ValueError, AttributeError):
                    code = None
            raise SupabaseError(error.code, code) from None
        except (URLError, TimeoutError, ValueError):
            raise SupabaseError() from None
