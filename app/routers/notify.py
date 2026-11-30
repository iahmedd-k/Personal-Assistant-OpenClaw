import hmac
import logging
from typing import Optional

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.services.whatsapp_service import format_whatsapp_message, whatsapp_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/notify", tags=["Notify"])


class NotifyRequest(BaseModel):
    message: Optional[str] = Field(default=None, max_length=20000)
    subject: Optional[str] = Field(default=None, max_length=500)
    body: Optional[str] = Field(default=None, max_length=20000)
    source: Optional[str] = Field(default=None, max_length=100)


def _build_notification_text(payload: NotifyRequest) -> str:
    subject = (payload.subject or "").strip()
    content = (payload.message or payload.body or "").strip()
    source = (payload.source or "").strip()

    if not subject and not content:
        raise HTTPException(
            status_code=422,
            detail="Notification must include message, body, or subject.",
        )

    parts = []
    if subject and source:
        parts.append(f"**[{source}] {subject}**")
    elif subject:
        parts.append(f"**{subject}**")
    elif source:
        parts.append(f"**[{source}]**")

    if content:
        parts.append(content)

    formatted = format_whatsapp_message("\n\n".join(parts))
    if not formatted:
        raise HTTPException(
            status_code=422,
            detail="Notification has no sendable text after formatting.",
        )
    if len(formatted) > 4000:
        formatted = f"{formatted[:3997]}..."
    return formatted


def _resolve_owner_recipient() -> str:
    recipient = (
        settings.WHATSAPP_OWNER_ID
        or settings.WHATSAPP_PHONE_NUMBER
        or whatsapp_service.phone_number
        or ""
    ).strip()
    if not recipient:
        raise HTTPException(
            status_code=503,
            detail="No owner WhatsApp number is configured.",
        )
    return recipient


@router.post("")
async def send_notification(
    payload: NotifyRequest,
    x_notify_secret: Optional[str] = Header(default=None, alias="X-Notify-Secret"),
):
    """Format an incoming app notification for WhatsApp and send it immediately to the owner."""
    if settings.NOTIFY_SECRET:
        if not x_notify_secret or not hmac.compare_digest(x_notify_secret, settings.NOTIFY_SECRET):
            raise HTTPException(status_code=403, detail="Invalid or missing X-Notify-Secret.")

    formatted_message = _build_notification_text(payload)
    recipient = _resolve_owner_recipient()

    try:
        result = whatsapp_service.send_message(recipient, formatted_message)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    logger.info("Forwarded notification from %s to WhatsApp owner.", payload.source or "external-app")
    return {
        "success": True,
        "recipient": recipient,
        "message_id": result.get("message_id"),
        "formatted_message": formatted_message,
    }
