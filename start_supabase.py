import getpass
import os
import subprocess
import sys
import warnings
from pathlib import Path


def main():
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = os.environ.get("SUPABASE_SECRET_KEY", "").strip()
            if not key:
                key = getpass.getpass("Supabase Secret key: ").strip()
            if not key:
                print("Can nhap Supabase Secret key.", file=sys.stderr)
                return 1
            code = os.environ.get("BOOKING_CTV_CODE")
            if code is None:
                code = getpass.getpass("Namecode quan tri CTV (Enter de bo qua): ").strip()
                if code.casefold().endswith("ctvvh"):
                    code = code[:-5].rstrip()
    except (getpass.GetPassWarning, EOFError):
        print("Hay chay lenh trong cua so PowerShell de nhap thong tin an.", file=sys.stderr)
        return 1
    environment = dict(
        os.environ,
        SUPABASE_URL="https://cfcgbggqnpvjvlhdonbv.supabase.co",
        SUPABASE_SECRET_KEY=key,
        BOOKING_CTV_CODE=code,
        BOOKING_HOST="127.0.0.1",
        BOOKING_PORT="8766",
    )
    server = Path(__file__).with_name("server.py")
    try:
        return subprocess.call([sys.executable, "-u", str(server)], env=environment)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
