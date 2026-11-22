from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, List
from app.services.academic_service import academic_service

router = APIRouter(prefix="/api/academic", tags=["Academic"])

class AssignmentCreate(BaseModel):
    title: str
    course: str = "General"
    due_date: Optional[str] = None
    priority: str = "medium"
    description: Optional[str] = ""
    source: Optional[str] = "Manual"

@router.get("/assignments")
async def get_assignments(status: Optional[str] = None):
    return academic_service.list_assignments(status=status)

@router.post("/assignments")
async def create_assignment(payload: AssignmentCreate):
    created = academic_service.add_assignment(
        title=payload.title,
        course=payload.course,
        due_date=payload.due_date,
        priority=payload.priority,
        description=payload.description or "",
        source=payload.source or "Manual"
    )
    return {"success": True, "assignment": created}

@router.put("/assignments/{assignment_id}/toggle")
async def toggle_assignment(assignment_id: int):
    updated = academic_service.toggle_assignment(assignment_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Assignment not found")
    return {"success": True, "assignment": updated}

@router.delete("/assignments/{assignment_id}")
async def delete_assignment(assignment_id: int):
    success = academic_service.delete_assignment(assignment_id)
    if not success:
        raise HTTPException(status_code=404, detail="Assignment not found")
    return {"success": True, "message": f"Assignment #{assignment_id} deleted"}

class GcrSyncPayload(BaseModel):
    ical_url: str

@router.post("/sync-gcr")
async def sync_gcr(payload: GcrSyncPayload):
    result = academic_service.sync_ical_calendar(payload.ical_url)
    return result

@router.get("/alerts/status")
async def get_alert_status():
    from app.services.alert_service import alert_service
    from datetime import datetime
    now = datetime.now(alert_service._get_tz())
    day_name = now.strftime("%A")
    from app.services.memory_service import memory_service
    today_classes = memory_service.get_day_schedule(day_name)
    return {
        "running": alert_service._running,
        "lead_time_minutes": alert_service.lead_time_minutes,
        "current_time": now.isoformat(),
        "day": day_name,
        "today_classes_count": len(today_classes),
        "today_classes": today_classes,
        "sent_alerts_today": [k for k in alert_service._sent_keys if k.startswith(now.strftime("%Y-%m-%d"))]
    }

@router.post("/alerts/check")
async def trigger_alert_check():
    from app.services.alert_service import alert_service
    alerts = alert_service.check_and_send_alerts()
    return {"success": True, "checked_at": datetime.now().isoformat(), "alerts_triggered": alerts}

@router.get("/reminders/preview")
async def preview_reminders():
    from app.services.alert_service import alert_service
    return {
        "morning_reminder_preview": alert_service.format_morning_reminder(),
        "night_reminder_preview": alert_service.format_night_reminder(),
        "next_scheduled_event": alert_service.get_next_run_time().isoformat()
    }

@router.post("/reminders/morning")
async def trigger_morning_reminder():
    from app.services.alert_service import alert_service
    res = alert_service.send_morning_reminder()
    return {"success": True, "result": res}

@router.post("/reminders/night")
async def trigger_night_reminder():
    from app.services.alert_service import alert_service
    res = alert_service.send_night_reminder()
    return {"success": True, "result": res}
