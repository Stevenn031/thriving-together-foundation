#!/usr/bin/env python3
"""Serve the site and store contact-form messages.

Run from this folder:

    python3 app.py

Then open http://127.0.0.1:8080
"""

import json
import re
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
MESSAGES = DATA / "messages.jsonl"
HOST = "127.0.0.1"
PORT = 8080
MAX_BODY = 20_000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
INTERESTS = {"general", "donate", "volunteer", "partner"}


class SiteHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/data") or self._is_unsafe(path):
            self.send_error(404)
            return
        super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/contact":
            self.send_error(404)
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY:
            self._reply(413, {"ok": False, "error": "That message is too long."})
            return

        raw = self.rfile.read(length).decode("utf-8", "replace")
        content_type = self.headers.get("Content-Type", "")
        if "application/json" in content_type:
            try:
                fields = json.loads(raw or "{}")
            except json.JSONDecodeError:
                self._reply(400, {"ok": False, "error": "Could not read that message."})
                return
            if not isinstance(fields, dict):
                self._reply(400, {"ok": False, "error": "Could not read that message."})
                return
        else:
            parsed = parse_qs(raw, keep_blank_values=True)
            fields = {key: values[0] for key, values in parsed.items()}

        error = self._save_message(fields)
        if error:
            self._reply(400, {"ok": False, "error": error})
            return

        if "application/json" in self.headers.get("Accept", "") or "application/json" in content_type:
            self._reply(200, {"ok": True})
            return

        self.send_response(303)
        self.send_header("Location", "/?sent=1#contact")
        self.end_headers()

    def _save_message(self, fields):
        name = str(fields.get("name", "")).strip()
        email = str(fields.get("email", "")).strip()
        message = str(fields.get("message", "")).strip()
        interest = str(fields.get("interest", "general")).strip().lower()
        if interest not in INTERESTS:
            interest = "general"
        if not name or len(name) > 120:
            return "Please add your name."
        if not EMAIL_RE.match(email) or len(email) > 200:
            return "Please add a valid email address."
        if len(message) > 4000:
            return "Please shorten your message."

        record = {
            "received_at": datetime.now(timezone.utc).isoformat(),
            "name": name,
            "email": email,
            "interest": interest,
            "message": message,
        }
        DATA.mkdir(exist_ok=True)
        with MESSAGES.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return ""

    def _reply(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _is_unsafe(path):
        return ".." in path.split("/")


def main():
    server = ThreadingHTTPServer((HOST, PORT), SiteHandler)
    print(f"Serving on http://{HOST}:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
