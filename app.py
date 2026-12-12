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
import smtplib
from email.message import EmailMessage
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import psycopg

ROOT = Path(__file__).resolve().parent
LEGACY_MESSAGES = ROOT / "data" / "messages.jsonl"
SCHEMA = ROOT / "schema.sql"


def load_env(path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env(ROOT / ".env")
HOST = "127.0.0.1"
PORT = 8080
MAX_BODY = 20_000
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://ttf:ttf@127.0.0.1:5432/thriving_together",
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
INTERESTS = {"general", "donate", "volunteer", "partner"}
INTEREST_LABELS = {
    "general": "getting involved",
    "donate": "giving",
    "volunteer": "volunteering",
    "partner": "a partnership",
}
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "thrivingtogetherfoundation.noreply@gmail.com")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").replace(" ", "")
REPLY_TO = os.environ.get("REPLY_TO", "thrivingtogetherfoundation@gmail.com")


class SiteHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if not self._is_public(path):
            self.send_error(404)
            return
        super().do_GET()

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        if path != "/contact":
            self.send_error(404)
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._reply(400, {"ok": False, "error": "Could not read that message."})
            return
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

        error, status = self._save_message(fields)
        if error:
            self._reply(status, {"ok": False, "error": error})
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
            return "Please add your name.", 400
        if not EMAIL_RE.match(email) or len(email) > 200:
            return "Please add a valid email address.", 400
        if len(message) > 4000:
            return "Please shorten your message.", 400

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
            return "We could not save your message just now. Please email us instead.", 503
        send_receipt(name, email, interest)
        return "", 200

    def _reply(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _is_public(path):
        if path != path.replace("\\", "/") or ".." in path.split("/"):
            return False
        if path in ("/", "/index.html"):
            return True
        if path.startswith("/css/") and path.endswith(".css"):
            return True
        return path.startswith("/images/") and path.lower().endswith(
            (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico")
        )


def send_receipt(name, email, interest):
    if not SMTP_PASSWORD:
        print("SMTP_PASSWORD is not set, so no receipt was sent.")
        return
    safe_name = " ".join(name.split())
    label = INTEREST_LABELS.get(interest, "getting involved")
    letter = EmailMessage()
    letter["Subject"] = "We received your message"
    letter["From"] = f"Thriving Together Foundation <{SMTP_USER}>"
    letter["To"] = email
    letter["Reply-To"] = REPLY_TO
    letter.set_content(
        f"Hello {safe_name},\n\n"
        "Thank you for writing to Thriving Together Foundation. "
        f"We have your message about {label}, and we will get back to you.\n\n"
        f"If you need to add anything, reply to this email or write to {REPLY_TO}.\n\n"
        "With care,\n"
        "Thriving Together Foundation\n"
        "Where humanity meets hope\n"
    )
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(SMTP_USER, SMTP_PASSWORD)
            smtp.send_message(letter)
    except (OSError, smtplib.SMTPException) as exc:
        print(f"Could not send receipt: {exc}")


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
