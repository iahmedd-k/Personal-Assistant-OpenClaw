import asyncio
from contextlib import asynccontextmanager
import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import chat, whatsapp, openclaw, tools, email, academic, expense, notify


@asynccontextmanager
async def lifespan(_app: FastAPI):
    from app.services.whatsapp_service import whatsapp_service

    if os.getenv("WHATSAPP_BRIDGE_AUTOSTART", "").casefold() == "true":
        status = whatsapp_service.start_baileys_bridge()
        if status.get("error"):
            raise RuntimeError(f"Unable to start WhatsApp bridge: {status['error']}")

    bridge_monitor_task = asyncio.create_task(whatsapp_service.monitor_baileys_bridge())
    from app.services.alert_service import alert_service
    alert_task = asyncio.create_task(alert_service.start_alert_loop())
    try:
        yield
    finally:
        bridge_monitor_task.cancel()
        alert_service.stop_alert_loop()
        alert_task.cancel()


# Create FastAPI Headless Backend App
app = FastAPI(
    title=f"{settings.ASSISTANT_NAME} - Headless Backend",
    description="Headless Personal AI Assistant powered by Groq LPU inference, OpenClaw, Google Sheets, and WhatsApp integration.",
    version="2.0.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API Routers
app.include_router(chat.router)
app.include_router(whatsapp.router)
app.include_router(openclaw.router)
app.include_router(tools.router)
app.include_router(email.router)
app.include_router(academic.router)
app.include_router(expense.router)
app.include_router(notify.router)

@app.get("/")
async def root():
    """Headless API root returning system status and available endpoints."""
    return {
        "status": "online",
        "mode": "headless",
        "assistant": settings.ASSISTANT_NAME,
        "owner": settings.ASSISTANT_OWNER,
        "groq_model": settings.GROQ_MODEL,
        "whatsapp_channel": "active",
        "endpoints": {
            "whatsapp_webhook": "/api/whatsapp/webhook",
            "chat": "/api/chat",
            "health": "/health",
            "expenses": "/api/expense",
            "academic": "/api/academic",
            "email": "/api/email",
            "tools": "/api/tools",
            "openclaw": "/api/openclaw",
            "notify": "/api/notify"
        }
    }

@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "mode": "headless",
        "assistant": settings.ASSISTANT_NAME,
        "groq_model": settings.GROQ_MODEL,
        "groq_ready": bool(settings.GROQ_API_KEY),
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=settings.HOST, port=settings.PORT, reload=False)
