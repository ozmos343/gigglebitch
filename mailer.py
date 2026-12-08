"""pluggable SMTP sender for email verification (spec: community-design §3.8).

plain SMTP, driven by env vars — no new dependency, no fake sender,
no log-only fallback. the transport choice (oz, Dec 7, 2026: Gmail
SMTP vs Resend) lands as env vars, not a code change: either one is
an SMTP host + credentials.

env:
  SMTP_HOST — the relay host. unset means the mailer is not configured.
  SMTP_PORT — default 587. port 465 uses SMTP-over-SSL, anything else
              uses STARTTLS unless SMTP_TLS=0.
  SMTP_USER / SMTP_PASS — login credentials; both optional (some
              relays are open, Gmail is not).
  SMTP_FROM — the From address. unset means not configured.
  SMTP_TLS — "0" / "false" / "no" disables STARTTLS; anything else
             (or unset) enables it on non-465 ports.

configured means SMTP_HOST and SMTP_FROM are both set. when not
configured, auth.py refuses registration with a 503 before creating
anything — this module is never asked to send into the void.
"""

import os
import smtplib
from email.message import EmailMessage


class MailerError(Exception):
    pass


def smtp_config() -> dict | None:
    """the mailer config from env, or None when not configured."""
    host = (os.environ.get("SMTP_HOST") or "").strip()
    sender = (os.environ.get("SMTP_FROM") or "").strip()
    if not host or not sender:
        return None
    try:
        port = int(os.environ.get("SMTP_PORT") or "587")
    except ValueError:
        raise MailerError("SMTP_PORT is not a number")
    return {
        "host": host,
        "port": port,
        "user": os.environ.get("SMTP_USER") or "",
        "password": os.environ.get("SMTP_PASS") or "",
        "sender": sender,
        "tls": (os.environ.get("SMTP_TLS") or "1").strip().lower()
               not in ("0", "false", "no"),
    }


def mailer_configured() -> bool:
    """whether the mailer can send. never raises on a bad port — a
    misconfigured port is still 'configured' here; the send fails
    loudly instead, so a typo surfaces as a 502 at register time
    rather than a silent 503."""
    try:
        return smtp_config() is not None
    except MailerError:
        return True


def send_verification_email(to_email: str, verify_url: str) -> None:
    """send the verification mail. raises MailerError on any failure
    — the caller decides what that means (register rolls back and
    502s; resend swallows it so a failing relay cannot be used to
    probe whether an address exists)."""
    config = smtp_config()
    if config is None:
        raise MailerError("email verification is not configured yet")
    msg = EmailMessage()
    msg["From"] = config["sender"]
    msg["To"] = to_email
    msg["Subject"] = "verify your gigglebitch account"
    msg.set_content(
        "welcome to gigglebitch — one click and your account is verified:\n\n"
        f"{verify_url}\n\n"
        "this link is single-use and expires in about 24 hours. "
        "if you did not ask for this, ignore it — no account is usable "
        "until the address is verified.\n"
    )
    try:
        if config["port"] == 465:
            server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=15)
        else:
            server = smtplib.SMTP(config["host"], config["port"], timeout=15)
        with server:
            if config["port"] != 465 and config["tls"]:
                server.starttls()
            if config["user"] and config["password"]:
                server.login(config["user"], config["password"])
            server.send_message(msg)
    except MailerError:
        raise
    except Exception as e:
        raise MailerError(f"could not send verification email: {e}") from e
