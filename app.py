#!/usr/bin/env python3
"""Serve the site and store contact-form messages in PostgreSQL.

Start the database, then the site:

    docker compose up -d
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python app.py

Then open http://127.0.0.1:8080
"""

import json
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import psycopg

ROOT = Path(__file__).resolve().parent
LEGACY_MESSAGES = ROOT / "data" / "messages.jsonl"
SCHEMA = ROOT / "schema.sql"
HOST = "127.0.0.1"
PORT = 8080
MAX_BODY = 20_000
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://ttf:ttf@127.0.0.1:5432/thriving_together",
)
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

        try:
            with psycopg.connect(DATABASE_URL) as conn:
                conn.execute(
                    """
                    INSERT INTO contacts (name, email, interest, message)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (name, email, interest, message),
                )
        except psycopg.Error as exc:
            print(f"Could not save contact: {exc}")
            return "We could not save your message just now. Please email us instead."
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


def prepare_database():
    statements = [part.strip() for part in SCHEMA.read_text(encoding="utf-8").split(";") if part.strip()]
    with psycopg.connect(DATABASE_URL) as conn:
        for statement in statements:
            conn.execute(statement)
        _import_legacy_messages(conn)


def _import_legacy_messages(conn):
    if not LEGACY_MESSAGES.exists():
        return
    count = conn.execute("SELECT count(*) FROM contacts").fetchone()[0]
    if count:
        return
    with LEGACY_MESSAGES.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            conn.execute(
                """
                INSERT INTO contacts (received_at, name, email, interest, message)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    record.get("received_at"),
                    record.get("name", ""),
                    record.get("email", ""),
                    record.get("interest") or "general",
                    record.get("message") or "",
                ),
            )


def main():
    try:
        prepare_database()
    except psycopg.Error as exc:
        raise SystemExit(
            "PostgreSQL is not ready. Start it with `docker compose up -d` and try again.\n"
            f"{exc}"
        ) from exc
    server = ThreadingHTTPServer((HOST, PORT), SiteHandler)
    print(f"Serving on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
