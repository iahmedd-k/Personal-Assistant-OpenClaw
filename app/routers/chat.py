from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from app.services.groq_service import groq_service
from app.services.memory_service import memory_service

router = APIRouter(prefix="/api/chat", tags=["Chat"])

class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = "web-default"
    source: Optional[str] = "web"

class ChatResponse(BaseModel):
    response: str
    model: str
    source: str
    session_id: str

@router.post("", response_model=ChatResponse)
async def post_chat(request: ChatRequest):
    if not request.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    result = groq_service.chat(
        user_message=request.message,
        session_id=request.session_id or "web-default",
        source=request.source or "web"
    )
    return ChatResponse(**result)

@router.get("/history")
async def get_history(session_id: str = "web-default", limit: int = 50):
    return memory_service.get_chat_history(session_id=session_id, limit=limit)
