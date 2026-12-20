#!/usr/bin/env python3
"""Serve the site and store contact-form messages in PostgreSQL.

Start the database, then the site:

    docker compose up -d
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    .venv/bin/python app.py

Then open http://127.0.0.1:8080
"""

import html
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
        if str(fields.get("privacy", "")).strip().lower() not in {"yes", "on", "true", "1"}:
            return "Please confirm that you have read how we use your details.", 400

        try:
            with psycopg.connect(DATABASE_URL) as conn:
                conn.execute(
                    """
                    INSERT INTO contacts (name, email, interest, message, privacy_accepted_at)
                    VALUES (%s, %s, %s, %s, now())
                    """,
                    (name, email, interest, message),
                )
        except psycopg.Error as exc:
            print(f"Could not save contact: {exc}")
            return "We could not save your message just now. Please email us instead.", 503
        send_contact_mail(name, email, interest, message)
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


INSTAGRAM_URL = "https://www.instagram.com/thriving__togetherfoundation/"
TIKTOK_URL = "https://www.tiktok.com/@thriving.together.f?_r=1&_t=ZS-9CC1HV37J81"
RECEIPT_SUBJECT = "We received your message"


PAYBILL_NUMBER = "400200"
ACCOUNT_NUMBER = "42248"


def render_receipt(name, interest, message):
    """HTML receipt in a letter layout: header, note, ways to take part, and the paybill."""
    safe_name = " ".join(name.split()) or "friend"
    label = INTEREST_LABELS.get(interest, "getting involved")
    shown_name = html.escape(safe_name)
    shown_reply = html.escape(REPLY_TO)
    quote = message.strip()
    if quote:
        detail = html.escape(quote).replace("\n", "<br>")
        plain_quote = quote
    else:
        detail = f"You wrote to us about {html.escape(label)}."
        plain_quote = f"You wrote to us about {label}."
    reply_link = html.escape(f"mailto:{REPLY_TO}?subject=Re: {RECEIPT_SUBJECT}", quote=True)
    tiktok_href = html.escape(TIKTOK_URL, quote=True)

    plain = (
        f"Dear {safe_name},\n\n"
        "Thank you for writing to Thriving Together Foundation. "
        f"We have your message about {label}, and we will get back to you.\n\n"
        f"Your message\n{plain_quote}\n\n"
        "How you can be part of it\n"
        "1. Give your time. Tell us how you would like to volunteer.\n"
        "2. Partner with us. Bring a skill, a group, or an organisation alongside the work.\n"
        "3. Send a gift. Use the M-Pesa paybill below. It is paid into the foundation’s Co-operative Bank account.\n\n"
        f"M-Pesa paybill: {PAYBILL_NUMBER}\n"
        f"Account number: {ACCOUNT_NUMBER}\n\n"
        "With care,\n"
        "Thriving Together Foundation\n"
        "Where humanity meets hope\n"
        f"Email: {REPLY_TO}\n"
        f"Instagram: {INSTAGRAM_URL}\n"
        f"TikTok: {TIKTOK_URL}\n\n"
        "You are receiving this because you wrote to Thriving Together Foundation through the website. "
        "We keep your details for 12 months so we can reply. To see, correct, or delete them, "
        f"write to {REPLY_TO}.\n"
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;padding:0;background:#e7eaf6;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#e7eaf6;">
<tr><td align="center" style="padding:28px 12px;font-family:Arial,Helvetica,sans-serif;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:600px;max-width:600px;background:#ffffff;">
  <tr>
    <td align="center" style="background:#1c2754;padding:36px 32px 32px;border-radius:18px 18px 0 0;">
      <img src="cid:logo" width="72" height="72" alt="" style="display:block;width:72px;height:72px;border:0;border-radius:36px;margin:0 auto 16px;">
      <div style="font-size:12px;line-height:1.4;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:#c83484;">Thriving Together Foundation</div>
      <div style="margin-top:10px;font-size:32px;line-height:1.15;font-weight:700;color:#ffffff;">We received your message</div>
      <div style="margin-top:10px;font-size:16px;line-height:1.4;color:#d7def5;">Where humanity meets hope.</div>
    </td>
  </tr>
  <tr>
    <td style="padding:32px 36px 8px;color:#1c1c1c;font-size:16px;line-height:1.65;">
      <p style="margin:0 0 16px;">Dear {shown_name},</p>
      <p style="margin:0 0 16px;">Thank you for writing to Thriving Together Foundation. We have your message about {html.escape(label)}, and we will get back to you.</p>
      <p style="margin:0 0 16px;">We work so that people can eat, heal, stand as equals, and care for the earth. Your note helps us know how you want to take part.</p>
    </td>
  </tr>
  <tr>
    <td style="padding:8px 36px 8px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f2fb;border-left:4px solid #c83484;border-radius:12px;">
        <tr><td style="padding:18px 20px;font-family:Arial,Helvetica,sans-serif;color:#1c1c1c;">
          <div style="font-size:18px;line-height:1.3;font-weight:700;color:#c83484;">Your message</div>
          <p style="margin:12px 0 0;font-size:16px;line-height:1.6;">{detail}</p>
        </td></tr>
      </table>
    </td>
  </tr>
  <tr>
    <td style="padding:28px 36px 8px;font-family:Arial,Helvetica,sans-serif;color:#1c1c1c;">
      <h2 style="margin:0 0 16px;font-size:22px;line-height:1.3;font-weight:700;">How you can be part of it</h2>
      <p style="margin:0 0 4px;font-size:16px;line-height:1.4;font-weight:700;color:#c83484;">1. Give your time</p>
      <p style="margin:0 0 16px;font-size:16px;line-height:1.6;">Tell us how you would like to volunteer. We will write back and arrange the next step with you.</p>
      <p style="margin:0 0 4px;font-size:16px;line-height:1.4;font-weight:700;color:#c83484;">2. Partner with us</p>
      <p style="margin:0 0 16px;font-size:16px;line-height:1.6;">Bring a skill, a group, or an organisation. We listen first, then work side by side.</p>
      <p style="margin:0 0 4px;font-size:16px;line-height:1.4;font-weight:700;color:#c83484;">3. Send a gift</p>
      <p style="margin:0 0 16px;font-size:16px;line-height:1.6;">Use the M-Pesa paybill below. The gift is paid into the foundation’s Co-operative Bank account.</p>
    </td>
  </tr>
  <tr>
    <td style="padding:4px 36px 8px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f8ef;border:1px solid #c5d7b4;border-radius:12px;">
        <tr><td align="center" style="padding:22px 18px;font-family:Arial,Helvetica,sans-serif;">
          <div style="font-size:12px;line-height:1.4;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:#386424;">M-Pesa paybill</div>
          <div style="margin-top:8px;font-size:36px;line-height:1.1;font-weight:700;letter-spacing:.08em;color:#111111;">{PAYBILL_NUMBER}</div>
          <div style="margin-top:8px;font-size:16px;line-height:1.4;color:#3e4560;">Account number {ACCOUNT_NUMBER}</div>
          <div style="margin-top:8px;font-size:14px;line-height:1.4;color:#5c6570;">Every contribution is appreciated.</div>
        </td></tr>
      </table>
    </td>
  </tr>
  <tr>
    <td style="padding:28px 36px 8px;font-family:Arial,Helvetica,sans-serif;color:#1c1c1c;font-size:16px;line-height:1.65;">
      <p style="margin:0 0 16px;">Whether you give time, a partnership, or a gift, we are glad you wrote. Reply to this email if you want to add anything.</p>
      <p style="margin:0 0 4px;">With care,</p>
      <p style="margin:0 0 4px;font-size:18px;font-weight:700;">Thriving Together Foundation</p>
      <p style="margin:0 0 12px;"><a href="{reply_link}" style="color:#c83484;text-decoration:none;font-weight:700;">Where humanity meets hope</a></p>
      <p style="margin:0 0 4px;"><strong>Email:</strong> <a href="{reply_link}" style="color:#586cd0;">{shown_reply}</a></p>
      <p style="margin:0 0 4px;"><strong>Instagram:</strong> <a href="{INSTAGRAM_URL}" style="color:#586cd0;">@thriving__togetherfoundation</a></p>
      <p style="margin:0;"><strong>TikTok:</strong> <a href="{tiktok_href}" style="color:#586cd0;">@thriving.together.f</a></p>
    </td>
  </tr>
  <tr>
    <td align="center" style="background:#1c2754;padding:28px 24px;border-radius:0 0 18px 18px;">
      <div style="font-size:14px;line-height:1.4;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#c83484;">Where humanity meets hope.</div>
      <div style="margin-top:8px;font-size:14px;line-height:1.5;color:#ffffff;">Thriving Together Foundation</div>
      <div style="margin-top:4px;font-size:13px;line-height:1.5;color:#d7def5;">Hunger. Mental health. Gender equality. The planet.</div>
    </td>
  </tr>
</table>
<p style="max-width:600px;margin:16px auto 0;font-size:12px;line-height:1.5;color:#5c6570;">You are receiving this because you wrote to Thriving Together Foundation through the website. We keep your details for 12 months so we can reply. To see, correct, or delete them, write to {shown_reply}.</p>
</td></tr>
</table>
</body>
</html>
"""
    return plain, page


def render_inbox_copy(name, email, interest, message):
    """Short note for the foundation inbox, with the visitor's own words."""
    safe_name = " ".join(name.split()) or "Someone"
    label = INTEREST_LABELS.get(interest, "getting involved")
    quote = message.strip() or "(No message was typed.)"
    shown_name = html.escape(safe_name)
    shown_email = html.escape(email)
    shown_quote = html.escape(quote).replace("\n", "<br>")
    reply_link = html.escape(f"mailto:{email}", quote=True)
    plain = (
        f"{safe_name} wrote through the website about {label}.\n\n"
        f"Name: {safe_name}\n"
        f"Email: {email}\n"
        f"About: {label}\n\n"
        f"{quote}\n\n"
        "Reply to this email to write back to them.\n"
    )
    page = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:#f4f6f8;font-family:Arial,Helvetica,sans-serif;color:#17324a;">
  <table role="presentation" width="640" cellpadding="0" cellspacing="0" style="max-width:640px;background:#ffffff;">
    <tr><td style="padding:28px 32px;font-size:18px;line-height:1.5;">
      <p style="margin:0 0 16px;font-size:22px;line-height:1.3;font-weight:700;">{shown_name} wrote through the website about {html.escape(label)}.</p>
      <p style="margin:0 0 8px;"><strong>Name:</strong> {shown_name}</p>
      <p style="margin:0 0 8px;"><strong>Email:</strong> <a href="{reply_link}" style="color:#1a73e8;">{shown_email}</a></p>
      <p style="margin:0 0 16px;"><strong>About:</strong> {html.escape(label)}</p>
      <p style="margin:0 0 16px;">{shown_quote}</p>
      <p style="margin:0;">Reply to this email to write back to them.</p>
    </td></tr>
  </table>
</body>
</html>
"""
    return plain, page


def _letter(subject, recipient, reply_to, plain, page, with_images=False):
    letter = EmailMessage()
    letter["Subject"] = " ".join(subject.split())
    letter["From"] = f"Thriving Together Foundation <{SMTP_USER}>"
    letter["To"] = recipient
    letter["Reply-To"] = reply_to
    letter.set_content(plain)
    letter.add_alternative(page, subtype="html")
    if with_images:
        html_part = letter.get_payload()[1]
        html_part.add_related(
            (ROOT / "images" / "logo.png").read_bytes(),
            maintype="image",
            subtype="png",
            cid="<logo>",
        )
    return letter


def deliver(letters):
    if not SMTP_PASSWORD:
        print("SMTP_PASSWORD is not set, so no email was sent.")
        return
    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(SMTP_USER, SMTP_PASSWORD)
            for letter in letters:
                try:
                    smtp.send_message(letter)
                except smtplib.SMTPException as exc:
                    print(f"Could not send email to {letter['To']}: {exc}")
    except (OSError, smtplib.SMTPException) as exc:
        print(f"Could not send email: {exc}")


def send_contact_mail(name, email, interest, message=""):
    inbox_plain, inbox_page = render_inbox_copy(name, email, interest, message)
    receipt_plain, receipt_page = render_receipt(name, interest, message)
    deliver([
        _letter(
            f"New message from {' '.join(name.split())}",
            REPLY_TO,
            email,
            inbox_plain,
            inbox_page,
        ),
        _letter(
            RECEIPT_SUBJECT,
            email,
            REPLY_TO,
            receipt_plain,
            receipt_page,
            with_images=True,
        ),
    ])


def prepare_database():
    statements = [part.strip() for part in SCHEMA.read_text(encoding="utf-8").split(";") if part.strip()]
    with psycopg.connect(DATABASE_URL) as conn:
        for statement in statements:
            conn.execute(statement)
        _import_legacy_messages(conn)
        removed = conn.execute(
            "DELETE FROM contacts WHERE received_at < now() - interval '12 months'"
        ).rowcount
        if removed:
            print(f"Deleted {removed} contact message(s) older than 12 months.")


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
