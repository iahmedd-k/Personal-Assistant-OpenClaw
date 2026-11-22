from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from app.services.email_service import email_service
from app.services.groq_service import groq_service

router = APIRouter(prefix="/api/email", tags=["Email"])

class EmailConfigPayload(BaseModel):
    host: str
    port: int = 993
    username: str
    password: str
    use_ssl: bool = True

class CookieUpdatePayload(BaseModel):
    raw_json: Optional[str] = None
    sid: Optional[str] = None
    hsid: Optional[str] = None

@router.get("/inbox")
async def get_inbox(unread_only: bool = False, limit: int = 20):
    emails = email_service.get_emails(unread_only=unread_only, limit=limit)
    return {"total": len(emails), "emails": emails}

@router.post("/read/{email_id}")
async def mark_email_read(email_id: str):
    success = email_service.mark_as_read(email_id)
    return {"success": success}

@router.get("/config")
async def get_email_config():
    cfg = email_service.get_config()
    masked = dict(cfg)
    if masked.get("password"):
        masked["password"] = "••••••••"
    return masked

@router.post("/config")
async def update_email_config(payload: EmailConfigPayload):
    updated = email_service.update_config(
        host=payload.host,
        port=payload.port,
        username=payload.username,
        password=payload.password,
        use_ssl=payload.use_ssl
    )
    return {"success": True, "connected": updated.get("connected", False), "config": updated}

@router.get("/summary")
async def get_email_summary():
    emails = email_service.get_emails(limit=5)
    summary_prompt = "Summarize these recent student university emails into 2-3 brief bullet points:\n\n"
    for e in emails:
        summary_prompt += f"- From: {e.get('sender_name')} | Subject: {e.get('subject')} | Snippet: {e.get('snippet')}\n"
    
    ai_res = groq_service.chat(user_message=summary_prompt, session_id="email_summary", source="system")
    return {"summary": ai_res.get("response", ""), "email_count": len(emails)}

@router.get("/cookies/status")
async def get_cookies_status():
    """Returns the live status of university Google cookies."""
    return email_service.get_cookie_status()

@router.post("/cookies/update")
async def update_cookies(payload: CookieUpdatePayload):
    """Updates and validates new Google session cookies."""
    result = email_service.update_cookies(
        raw_json=payload.raw_json,
        sid=payload.sid,
        hsid=payload.hsid
    )
    return result
