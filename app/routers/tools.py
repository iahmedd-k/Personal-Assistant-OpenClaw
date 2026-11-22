from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Optional
from app.services.memory_service import memory_service

router = APIRouter(prefix="/api/tools", tags=["Tools"])

class NoteCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=10000)
    category: Optional[str] = Field(default="general", max_length=50)

class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    priority: Optional[str] = Field(default="medium", max_length=10)
    due_date: Optional[str] = Field(default=None, max_length=100)

class GoalCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    target_date: Optional[str] = Field(default=None, max_length=100)
    priority: Optional[str] = Field(default="high", max_length=10)

@router.get("/notes")
async def get_notes(category: Optional[str] = None):
    return memory_service.list_notes(category=category)

@router.post("/notes")
async def create_note(payload: NoteCreate):
    try:
        return memory_service.add_note(title=payload.title, content=payload.content, category=payload.category or "general")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.delete("/notes/{note_id}")
async def delete_note(note_id: int):
    success = memory_service.delete_note(note_id)
    if not success:
        raise HTTPException(status_code=404, detail="Note not found")
    return {"success": True, "message": f"Note #{note_id} deleted"}

@router.get("/tasks")
async def get_tasks(include_completed: bool = False):
    return memory_service.list_tasks(include_completed=include_completed)

@router.post("/tasks")
async def create_task(payload: TaskCreate):
    try:
        return memory_service.add_task(title=payload.title, priority=payload.priority or "medium", due_date=payload.due_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.put("/tasks/{task_id}/complete")
async def complete_task(task_id: int):
    success = memory_service.complete_task(task_id)
    if not success:
        existing_task = next(
            (
                task for task in memory_service.list_tasks(include_completed=True)
                if task.get("id") == task_id
            ),
            None,
        )
        if existing_task and existing_task.get("completed"):
            return {"success": True, "message": f"Task #{task_id} was already completed."}
        raise HTTPException(status_code=404, detail="Task not found")
    return {"success": True, "message": f"Task #{task_id} completed"}

@router.delete("/tasks/{task_id}")
async def delete_task(task_id: int):
    success = memory_service.delete_task(task_id)
    if not success:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"success": True, "message": f"Task #{task_id} deleted"}

@router.get("/goals")
async def get_goals(include_completed: bool = False):
    return memory_service.list_goals(include_completed=include_completed)

@router.post("/goals")
async def create_goal(payload: GoalCreate):
    try:
        return memory_service.add_goal(title=payload.title, target_date=payload.target_date, priority=payload.priority or "high")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.get("/schedule")
async def get_schedule(day: Optional[str] = None):
    if day:
        return {"day": day, "classes": memory_service.get_day_schedule(day)}
    return memory_service.get_schedule()
