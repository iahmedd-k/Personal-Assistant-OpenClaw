import base64
import binascii
import json
from fastapi import APIRouter, Request, Response, Query, HTTPException
from pydantic import BaseModel, Field
from typing import Optional
from app.config import settings
from app.services.whatsapp_service import whatsapp_service

router = APIRouter(prefix="/api/whatsapp", tags=["WhatsApp"])

class SendMessageRequest(BaseModel):
    recipient: str = Field(min_length=1, max_length=40)
    message: str = Field(min_length=1, max_length=4000)

class PairRequest(BaseModel):
    phone_number: Optional[str] = Field(default=None, max_length=40)

@router.get("/status")
async def get_status():
    return whatsapp_service.get_status()

@router.get("/qr.png", include_in_schema=False)
async def get_pairing_qr():
    status = whatsapp_service.get_status()
    qr_image = status.get("qr_image")
    if status.get("status") != "waiting_qr_scan" or not qr_image:
        raise HTTPException(status_code=404, detail="No WhatsApp pairing QR is available.")
    if not qr_image.startswith("data:image/png;base64,"):
        raise HTTPException(status_code=500, detail="WhatsApp pairing QR data is invalid.")
    try:
        image_bytes = base64.b64decode(qr_image.split(",", 1)[1], validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(status_code=500, detail="WhatsApp pairing QR data is invalid.") from exc
    return Response(
        content=image_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )

@router.post("/pair")
async def start_pairing(payload: Optional[PairRequest] = None):
    """Initiates WhatsApp QR pairing using real Baileys gateway bridge."""
    if payload and payload.phone_number:
        whatsapp_service.phone_number = payload.phone_number
    status = whatsapp_service.start_baileys_bridge()
    if status.get("error"):
        raise HTTPException(status_code=503, detail=status["error"])
    return {
        "success": True,
        "message": "WhatsApp Baileys Gateway initialized. Real cryptographic QR code is active.",
        "data": status
    }

@router.post("/disconnect")
async def disconnect():
    whatsapp_service.set_disconnected()
    return {"success": True, "message": "WhatsApp unlinked.", "status": whatsapp_service.get_status()}

@router.get("/webhook")
async def verify_webhook(
    mode: Optional[str] = Query(None, alias="hub.mode"),
    token: Optional[str] = Query(None, alias="hub.verify_token"),
    challenge: Optional[str] = Query(None, alias="hub.challenge"),
):
    """Standard Meta WhatsApp Cloud API webhook challenge verification."""
    if mode == "subscribe" and token == settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN:
        return Response(content=challenge, media_type="text/plain")
    if not token:
        return {"status": "active", "verify_token_configured": bool(settings.WHATSAPP_WEBHOOK_VERIFY_TOKEN)}
    raise HTTPException(status_code=403, detail="Verification token mismatch.")

@router.post("/webhook")
async def receive_webhook(request: Request):
    """
    Accepts incoming WhatsApp webhooks (both Meta Cloud API format and generic/OpenClaw JSON format).
    Processes message through Groq Assistant and logs the reply.
    """
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Webhook body must be valid JSON.") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Webhook body must be a JSON object.")

    # Case 1: Standard simplified format
    if "sender" in body and "message" in body:
        sender = body["sender"]
        message = body["message"]
        if not isinstance(sender, str) or not isinstance(message, str):
            raise HTTPException(status_code=422, detail="Sender and message must be text.")
        if not sender.strip() or not message.strip():
            raise HTTPException(status_code=422, detail="Sender and message cannot be empty.")
        result = await whatsapp_service.handle_incoming_message(
            sender=sender,
            text=message,
            message_id=body.get("message_id"),
        )
        return {"status": "processed", "result": result}

    # Case 2: Meta Cloud API format. Process every text-like message in the payload.
    results = []
    entries = body.get("entry", [])
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            changes = entry.get("changes", [])
            if not isinstance(changes, list):
                continue
            for change in changes:
                if not isinstance(change, dict):
                    continue
                value = change.get("value", {})
                if not isinstance(value, dict):
                    continue
                messages = value.get("messages", [])
                if not isinstance(messages, list):
                    continue
                for message in messages:
                    if not isinstance(message, dict):
                        continue
                    sender = message.get("from")
                    text = (
                        message.get("text", {}).get("body")
                        if isinstance(message.get("text"), dict)
                        else None
                    )
                    interactive = message.get("interactive", {})
                    if not text and isinstance(interactive, dict):
                        for reply_type in ("button_reply", "list_reply"):
                            reply = interactive.get(reply_type)
                            if isinstance(reply, dict):
                                text = reply.get("title") or reply.get("id")
                                if text:
                                    break
                    if not isinstance(sender, str) or not isinstance(text, str):
                        continue
                    if not sender.strip() or not text.strip():
                        continue
                    results.append(
                        await whatsapp_service.handle_incoming_message(
                            sender=sender,
                            text=text,
                            message_id=message.get("id"),
                        )
                    )

    if results:
        return {"status": "processed", "results": results}

    return {"status": "ignored", "reason": "No actionable text message found"}

@router.post("/send")
async def send_message(payload: SendMessageRequest):
    """Send only to a phone number explicitly configured in the owner allowlist."""
    try:
        result = whatsapp_service.send_message(payload.recipient, payload.message)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"success": True, "message_id": result.get("message_id")}

@router.get("/messages")
async def get_messages(limit: int = Query(default=50, ge=1, le=500)):
    return whatsapp_service.messages[-limit:]
