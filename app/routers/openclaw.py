from fastapi import APIRouter
from app.services.openclaw_service import openclaw_service

router = APIRouter(prefix="/api/openclaw", tags=["OpenClaw"])

@router.get("/status")
async def get_status():
    return openclaw_service.get_status()

@router.get("/config")
async def get_config():
    return openclaw_service.get_config()

@router.post("/gateway/start")
async def start_gateway():
    return openclaw_service.start_gateway()

@router.post("/gateway/stop")
async def stop_gateway():
    return openclaw_service.stop_gateway()
