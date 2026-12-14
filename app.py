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


def render_receipt(name, interest, message):
    """HTML receipt laid out like an event invitation: banner, details, about, reply, channels."""
    safe_name = " ".join(name.split()) or "friend"
    label = INTEREST_LABELS.get(interest, "getting involved")
    shown_name = html.escape(safe_name)
    shown_reply = html.escape(REPLY_TO)
    quote = " ".join(message.split())
    if quote:
        detail = html.escape(quote)
    else:
        detail = f"You wrote to us about {html.escape(label)}."
    reply_link = html.escape(f"mailto:{REPLY_TO}?subject=Re: {RECEIPT_SUBJECT}", quote=True)

    plain = (
        f"Hello {safe_name},\n\n"
        "Thank you for writing to Thriving Together Foundation. "
        f"We have your message about {label}, and we will get back to you.\n\n"
        f"Your message\n{quote or f'You wrote to us about {label}.'}\n\n"
        f"Reply\n{REPLY_TO}\n\n"
        "About Thriving Together Foundation\n"
        "We work to end hunger, protect mental health, advance gender equality "
        "and care for our planet, so that every person and community can thrive.\n"
        "- Zero Hunger. Food on the table, and support for lasting food security.\n"
        "- Mental Health. Safe spaces, listening, and support for healing.\n"
        "- Gender Equality. Equal opportunity for women, girls, and everyone.\n"
        "- Climate and Environment. Conservation, tree planting, and climate action.\n\n"
        "We'll be in touch.\n\n"
        f"Reply: {REPLY_TO}\n\n"
        "Join the community channels:\n"
        f"- Instagram: {INSTAGRAM_URL}\n"
        f"- TikTok: {TIKTOK_URL}\n"
        f"- Email: {REPLY_TO}\n\n"
        "Thriving Together Foundation exists to bring hope where it is needed most. "
        "We listen first, partner locally, and measure what matters.\n\n"
        "With care,\n"
        "Thriving Together Foundation\n"
        "Where humanity meets hope\n"
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f4f6f8;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f6f8;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="640" cellpadding="0" cellspacing="0" style="width:640px;max-width:640px;background:#ffffff;">
  <tr>
    <td style="background:#111111;padding:28px 32px;">
      <table role="presentation" cellpadding="0" cellspacing="0"><tr>
        <td style="padding-right:16px;" valign="middle">
          <img src="cid:logo" width="72" height="72" alt="Thriving Together Foundation" style="display:block;width:72px;height:72px;border:0;border-radius:36px;">
        </td>
        <td valign="middle" style="font-family:Arial,Helvetica,sans-serif;color:#ffffff;">
          <div style="font-size:28px;line-height:1.1;font-weight:700;">Thriving Together</div>
          <div style="font-size:18px;line-height:1.3;font-weight:400;color:#d7d7d7;">Foundation</div>
        </td>
      </tr></table>
    </td>
  </tr>
  <tr>
    <td style="padding:0;line-height:0;font-size:0;">
      <img src="cid:hero" width="640" alt="Community members planting trees and sharing food together outdoors" style="display:block;width:100%;max-width:640px;height:auto;border:0;">
    </td>
  </tr>
  <tr>
    <td style="padding:36px 40px 8px;font-family:Arial,Helvetica,sans-serif;color:#17324a;">
      <h1 style="margin:0 0 28px;font-size:28px;line-height:1.25;font-weight:700;">Thank you, {shown_name}. We received your message about {html.escape(label)}.</h1>
      <table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 28px;">
        <tr>
          <td width="56" valign="top" style="padding-top:2px;font-size:28px;line-height:1;">&#128197;</td>
          <td valign="top" style="font-family:Arial,Helvetica,sans-serif;color:#17324a;">
            <div style="font-size:22px;line-height:1.3;font-weight:700;">Your message</div>
            <div style="margin-top:6px;font-size:18px;line-height:1.45;">{detail}</div>
          </td>
        </tr>
      </table>
      <table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 8px;">
        <tr>
          <td width="56" valign="top" style="padding-top:2px;font-size:28px;line-height:1;">&#128205;</td>
          <td valign="top" style="font-family:Arial,Helvetica,sans-serif;color:#17324a;">
            <div style="font-size:22px;line-height:1.3;font-weight:700;">Reply</div>
            <div style="margin-top:6px;font-size:18px;line-height:1.45;">
              <a href="{reply_link}" style="color:#e3941a;text-decoration:underline;">{shown_reply}</a>
            </div>
          </td>
        </tr>
      </table>
    </td>
  </tr>
  <tr>
    <td style="padding:28px 40px 8px;font-family:Arial,Helvetica,sans-serif;color:#17324a;">
      <h2 style="margin:0 0 16px;font-size:26px;line-height:1.25;font-weight:700;">About Thriving Together Foundation</h2>
      <p style="margin:0 0 16px;font-size:18px;line-height:1.5;">We work to end hunger, protect mental health, advance gender equality and care for our planet, so that every person and community can thrive. We listen first, partner locally, and measure what matters.</p>
      <ul style="margin:0 0 20px;padding:0 0 0 22px;font-size:18px;line-height:1.5;">
        <li style="margin:0 0 8px;">Zero Hunger. Food on the table, and support for lasting food security.</li>
        <li style="margin:0 0 8px;">Mental Health. Safe spaces, listening, and support for healing.</li>
        <li style="margin:0 0 8px;">Gender Equality. Equal opportunity for women, girls, and everyone.</li>
        <li style="margin:0;">Climate and Environment. Conservation, tree planting, and climate action.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td style="padding:8px 40px 8px;line-height:0;font-size:0;">
      <img src="cid:hero" width="560" alt="" style="display:block;width:100%;max-width:560px;height:auto;border:0;">
    </td>
  </tr>
  <tr>
    <td style="padding:28px 40px 8px;font-family:Arial,Helvetica,sans-serif;color:#17324a;font-size:18px;line-height:1.5;">
      We'll be in touch.
    </td>
  </tr>
  <tr>
    <td align="center" style="padding:28px 40px 12px;font-family:Arial,Helvetica,sans-serif;color:#17324a;">
      <div style="font-size:18px;line-height:1.4;font-weight:600;">Need to add something?</div>
      <div style="height:16px;line-height:16px;font-size:16px;">&nbsp;</div>
      <a href="{reply_link}" style="display:inline-block;background:#f5a623;color:#ffffff;font-size:16px;line-height:1;font-weight:700;text-decoration:none;padding:14px 28px;border-radius:8px;">Reply</a>
    </td>
  </tr>
  <tr>
    <td style="padding:36px 40px 40px;font-family:Arial,Helvetica,sans-serif;color:#17324a;">
      <h2 style="margin:0 0 12px;font-size:22px;line-height:1.3;font-weight:700;">Join the community channels:</h2>
      <ul style="margin:0 0 28px;padding:0 0 0 22px;font-size:18px;line-height:1.7;">
        <li>Instagram: <a href="{INSTAGRAM_URL}" style="color:#1a73e8;text-decoration:underline;">@thriving__togetherfoundation</a></li>
        <li>TikTok: <a href="{html.escape(TIKTOK_URL, quote=True)}" style="color:#1a73e8;text-decoration:underline;">@thriving.together.f</a></li>
        <li>Email: <a href="{reply_link}" style="color:#1a73e8;text-decoration:underline;">{shown_reply}</a></li>
      </ul>
      <p style="margin:0;font-size:18px;line-height:1.5;font-weight:700;">Thriving Together Foundation exists to bring hope where it is needed most. Guided by faith and compassion, we tackle hunger, mental health, gender inequality and climate change. Every person deserves the chance to flourish, and we do our best work side by side.</p>
    </td>
  </tr>
</table>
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
        html_part.add_related(
            (ROOT / "images" / "hero.jpg").read_bytes(),
            maintype="image",
            subtype="jpeg",
            cid="<hero>",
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
