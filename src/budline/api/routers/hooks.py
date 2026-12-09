from __future__ import annotations

import hashlib
import hmac
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse

from budline.alerts.sender import handle_inbound_sms
from budline.api.deps import NowDep, SessionDep

router = APIRouter(prefix="/hooks", tags=["hooks"])


def signature(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@router.post("/sms", response_class=PlainTextResponse)
async def inbound_sms(request: Request, session: SessionDep, now: NowDep) -> str:
    """Gateway posts form fields From and Body, signed with HMAC-SHA256 of the raw body."""
    secret = request.app.state.settings.alerts.inbound_secret
    if not secret:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "inbound sms not enabled")
    body = await request.body()
    given = request.headers.get("x-budline-signature", "")
    if not hmac.compare_digest(given, signature(secret, body)):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "bad signature")
    form = {k: v[0] for k, v in parse_qs(body.decode(), keep_blank_values=True).items()}
    sender, text = form.get("From", ""), form.get("Body", "")
    if not sender:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "missing From")
    return handle_inbound_sms(session, sender, text, now).reply
