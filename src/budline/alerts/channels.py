from __future__ import annotations

import hashlib
import hmac
import json
import smtplib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol


class DeliveryFailed(Exception):
    def __init__(self, message: str, retry: bool = True) -> None:
        super().__init__(message)
        self.retry = retry


class Transport(Protocol):
    channel: str

    def send(self, address: str, body: str, subject: str) -> str | None: ...


@dataclass
class SmsGateway:
    """Generic JSON-over-HTTP SMS gateway: POST {to, body}, bearer key."""

    url: str
    api_key: str
    timeout: float = 10.0
    channel: str = "sms"
    max_chars: int = 459

    def send(self, address: str, body: str, subject: str) -> str | None:
        text = body if len(body) <= self.max_chars else body[: self.max_chars - 1] + "…"
        payload = json.dumps({"to": address, "body": text}).encode()
        req = urllib.request.Request(
            self.url,
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode() or "{}"
        except urllib.error.HTTPError as exc:
            raise DeliveryFailed(f"gateway said {exc.code}", retry=exc.code >= 500 or exc.code == 429) from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise DeliveryFailed(f"gateway unreachable: {exc}") from None
        try:
            return str(json.loads(raw).get("id") or "")
        except (ValueError, AttributeError):
            return None


@dataclass
class Webhook:
    """POST the JSON body as-is, signed with HMAC-SHA256 in X-Budline-Signature."""

    secret: str
    timeout: float = 10.0
    channel: str = "webhook"

    def send(self, address: str, body: str, subject: str) -> str | None:
        raw = body.encode()
        sig = hmac.new(self.secret.encode(), raw, hashlib.sha256).hexdigest()
        req = urllib.request.Request(
            address,
            data=raw,
            method="POST",
            headers={"Content-Type": "application/json", "X-Budline-Signature": sig, "X-Budline-Subject": subject},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return str(resp.status)
        except urllib.error.HTTPError as exc:
            raise DeliveryFailed(f"webhook said {exc.code}", retry=exc.code >= 500 or exc.code == 429) from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise DeliveryFailed(f"webhook unreachable: {exc}") from None


@dataclass
class SmtpMail:
    host: str
    port: int = 587
    sender: str = "frost@localhost"
    username: str | None = None
    password: str | None = None
    starttls: bool = True
    channel: str = "email"

    def send(self, address: str, body: str, subject: str) -> str | None:
        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = address
        msg["Subject"] = subject
        msg.set_content(body)
        try:
            with smtplib.SMTP(self.host, self.port, timeout=15) as smtp:
                if self.starttls:
                    smtp.starttls()
                if self.username:
                    smtp.login(self.username, self.password or "")
                smtp.send_message(msg)
        except smtplib.SMTPRecipientsRefused:
            raise DeliveryFailed(f"recipient refused: {address}", retry=False) from None
        except (smtplib.SMTPException, OSError) as exc:
            raise DeliveryFailed(f"smtp: {exc}") from None
        return msg.get("Message-ID")


@dataclass
class Recorder:
    """Keeps messages in memory. Used in tests and for dry runs."""

    channel: str
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    fail_with: DeliveryFailed | None = None

    def send(self, address: str, body: str, subject: str) -> str | None:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append((address, subject, body))
        return f"{self.channel}-{len(self.sent)}"


def transports_from_settings(alert_settings) -> dict[str, Transport]:
    out: dict[str, Transport] = {}
    if alert_settings.sms_gateway_url and alert_settings.sms_api_key:
        out["sms"] = SmsGateway(alert_settings.sms_gateway_url, alert_settings.sms_api_key)
    if alert_settings.smtp_host:
        out["email"] = SmtpMail(alert_settings.smtp_host, alert_settings.smtp_port, alert_settings.smtp_from)
    if alert_settings.webhook_secret:
        out["webhook"] = Webhook(alert_settings.webhook_secret)
    return out
