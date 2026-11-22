import logging
import json
import requests
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional
from app.config import settings

logger = logging.getLogger(__name__)


class MemoryService:
    def __init__(self):
        self.data_dir = settings.DATA_DIR
        self.notes_file = self.data_dir / "notes.json"
        self.tasks_file = self.data_dir / "tasks.json"
        self.goals_file = self.data_dir / "goals.json"
        self.history_file = self.data_dir / "chat_history.json"
        self.schedule_file = self.data_dir / "class_schedule.json"
        self.expense_config_file = self.data_dir / "expense_config.json"
        self.pending_actions_file = self.data_dir / "pending_actions.json"
        self._init_files()

    def _init_files(self):
        for f in [self.notes_file, self.tasks_file, self.goals_file, self.history_file]:
            if not f.exists():
                f.write_text("[]", encoding="utf-8")
        if not self.pending_actions_file.exists():
            self.pending_actions_file.write_text("{}", encoding="utf-8")

    def _read_json(self, file_path: Path) -> List[Dict[str, Any]]:
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Unable to read valid JSON from {file_path.name}.") from exc
        if not isinstance(data, list):
            raise ValueError(f"Invalid data in {file_path.name}: expected a JSON list.")
        return data

    def _write_json(self, file_path: Path, data: List[Dict[str, Any]]):
        temp_file = file_path.with_suffix(file_path.suffix + ".tmp")
        temp_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        temp_file.replace(file_path)

    def get_pending_action(self, session_id: str) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(self.pending_actions_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Pending conversation actions are unreadable.") from exc
        if not isinstance(data, dict):
            raise ValueError("Pending conversation actions must be a JSON object.")
        action = data.get(session_id)
        return action if isinstance(action, dict) else None

    def set_pending_action(self, session_id: str, action: Dict[str, Any]) -> None:
        try:
            data = json.loads(self.pending_actions_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Pending conversation actions are unreadable.") from exc
        if not isinstance(data, dict):
            raise ValueError("Pending conversation actions must be a JSON object.")
        data[session_id] = action
        temp_file = self.pending_actions_file.with_suffix(".json.tmp")
        temp_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        temp_file.replace(self.pending_actions_file)

    def clear_pending_action(self, session_id: str) -> None:
        try:
            data = json.loads(self.pending_actions_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Pending conversation actions are unreadable.") from exc
        if not isinstance(data, dict):
            raise ValueError("Pending conversation actions must be a JSON object.")
        if session_id in data:
            del data[session_id]
            temp_file = self.pending_actions_file.with_suffix(".json.tmp")
            temp_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            temp_file.replace(self.pending_actions_file)

    def _get_webhook_url(self) -> Optional[str]:
        if not self.expense_config_file.exists():
            return None
        try:
            cfg = json.loads(self.expense_config_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Expense configuration is unreadable; task sync was not attempted.") from exc
        if not isinstance(cfg, dict):
            raise ValueError("Expense configuration must be a JSON object.")
        return cfg.get("google_sheet_webhook")

    def _sync_to_google_sheet(self, item: Dict[str, Any]) -> bool:
        """Sends Task or Goal payload to Google Apps Script Webhook (targeting 'Tasks' tab)."""
        try:
            webhook_url = self._get_webhook_url()
            if not webhook_url:
                return False
            payload = {
                "action": "task",
                "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "type": item.get("type", "Task"),
                "title": item.get("title", ""),
                "deadline": item.get("due_date") or item.get("deadline") or "None",
                "priority": str(item.get("priority", "Medium")).capitalize(),
                "status": "Completed" if item.get("completed") else "Pending"
            }
            res = requests.post(webhook_url, json=payload, headers={"Content-Type": "application/json"}, timeout=6)
            if not res.ok:
                return False
            try:
                data = res.json()
                return isinstance(data, dict) and data.get("status") == "success"
            except ValueError:
                return False
        except (ValueError, requests.RequestException) as exc:
            logger.warning("Google Sheets task sync failed (%s).", type(exc).__name__)
            return False

    # Notes API
    def add_note(self, title: str, content: str, category: str = "general") -> Dict[str, Any]:
        title = title.strip()
        content = content.strip()
        if not title or not content:
            raise ValueError("A note needs a non-empty title and content.")
        notes = self._read_json(self.notes_file)
        note = {
            "id": len(notes) + 1,
            "title": title,
            "content": content,
            "category": category,
            "created_at": datetime.now().isoformat()
        }
        notes.append(note)
        self._write_json(self.notes_file, notes)
        return note

    def list_notes(self, category: Optional[str] = None) -> List[Dict[str, Any]]:
        notes = self._read_json(self.notes_file)
        if category:
            return [n for n in notes if n.get("category", "").lower() == category.lower()]
        return notes

    def delete_note(self, note_id: int) -> bool:
        notes = self._read_json(self.notes_file)
        new_notes = [n for n in notes if n.get("id") != note_id]
        if len(new_notes) != len(notes):
            self._write_json(self.notes_file, new_notes)
            return True
        return False

    # Tasks API
    def add_task(
        self,
        title: str,
        priority: str = "medium",
        due_date: Optional[str] = None,
        task_type: str = "Task",
        sync_to_sheet: bool = True
    ) -> Dict[str, Any]:
        title = title.strip()
        if not title:
            raise ValueError("A task title cannot be empty.")
        if len(title) > 300:
            raise ValueError("A task title cannot exceed 300 characters.")
        normalized_priority = priority.strip().lower()
        if normalized_priority not in {"low", "medium", "high"}:
            raise ValueError("Task priority must be low, medium, or high.")
        if not task_type.strip():
            raise ValueError("Task type cannot be empty.")
        if due_date is not None:
            due_date = due_date.strip() or None
        tasks = self._read_json(self.tasks_file)
        new_id = (max([t.get("id", 0) for t in tasks]) + 1) if tasks else 1
        task = {
            "id": new_id,
            "title": title,
            "type": task_type.strip(),
            "priority": normalized_priority,
            "due_date": due_date,
            "completed": False,
            "created_at": datetime.now().isoformat(),
            "synced_to_sheet": False
        }
        if sync_to_sheet:
            task["synced_to_sheet"] = self._sync_to_google_sheet(task)

        tasks.append(task)
        self._write_json(self.tasks_file, tasks)
        return task

    def update_task_deadline(self, task_id: int, deadline: str) -> Optional[Dict[str, Any]]:
        deadline = deadline.strip()
        if not deadline:
            raise ValueError("A task deadline cannot be empty.")
        if task_id <= 0:
            return None
        tasks = self._read_json(self.tasks_file)
        target = None
        for t in tasks:
            if t.get("id") == task_id and not t.get("completed"):
                target = t
                break

        if target:
            target["due_date"] = deadline
            target["synced_to_sheet"] = self._sync_to_google_sheet(target)
            self._write_json(self.tasks_file, tasks)
            return target
        return None

    def get_latest_pending_deadline_task(self) -> Optional[Dict[str, Any]]:
        """Returns the most recent active task that does not have a deadline yet."""
        tasks = self._read_json(self.tasks_file)
        for t in reversed(tasks):
            if not t.get("completed") and not t.get("due_date"):
                return t
        return None

    def list_tasks(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        tasks = self._read_json(self.tasks_file)
        if not include_completed:
            return [t for t in tasks if not t.get("completed", False)]
        return tasks

    def complete_task(self, task_id: int) -> bool:
        tasks = self._read_json(self.tasks_file)
        found = False
        for t in tasks:
            if t.get("id") == task_id and not t.get("completed", False):
                t["completed"] = True
                t["completed_at"] = datetime.now().isoformat()
                t["synced_to_sheet"] = self._sync_to_google_sheet(t)
                found = True
                break
        if found:
            self._write_json(self.tasks_file, tasks)
        return found

    def delete_task(self, task_id: int) -> bool:
        tasks = self._read_json(self.tasks_file)
        new_tasks = [t for t in tasks if t.get("id") != task_id]
        if len(new_tasks) != len(tasks):
            self._write_json(self.tasks_file, new_tasks)
            return True
        return False

    # Goals API
    def add_goal(self, title: str, target_date: Optional[str] = None, priority: str = "high") -> Dict[str, Any]:
        title = title.strip()
        if not title:
            raise ValueError("A goal title cannot be empty.")
        if len(title) > 300:
            raise ValueError("A goal title cannot exceed 300 characters.")
        normalized_priority = priority.strip().lower()
        if normalized_priority not in {"low", "medium", "high"}:
            raise ValueError("Goal priority must be low, medium, or high.")
        if target_date is not None:
            target_date = target_date.strip() or None
        goals = self._read_json(self.goals_file)
        new_id = (max([g.get("id", 0) for g in goals]) + 1) if goals else 1
        goal = {
            "id": new_id,
            "title": title,
            "type": "Goal",
            "priority": normalized_priority,
            "target_date": target_date or "Ongoing",
            "completed": False,
            "created_at": datetime.now().isoformat(),
            "synced_to_sheet": False
        }
        goal["synced_to_sheet"] = self._sync_to_google_sheet(goal)
        goals.append(goal)
        self._write_json(self.goals_file, goals)

        return goal

    def list_goals(self, include_completed: bool = False) -> List[Dict[str, Any]]:
        goals = self._read_json(self.goals_file)
        if not include_completed:
            return [g for g in goals if not g.get("completed", False)]
        return goals

    def complete_goal(self, goal_id: int) -> bool:
        goals = self._read_json(self.goals_file)
        for goal in goals:
            if goal.get("id") == goal_id and not goal.get("completed", False):
                goal["completed"] = True
                goal["completed_at"] = datetime.now().isoformat()
                goal["synced_to_sheet"] = self._sync_to_google_sheet(goal)
                self._write_json(self.goals_file, goals)
                return True
        return False

    def delete_goal(self, goal_id: int) -> bool:
        goals = self._read_json(self.goals_file)
        remaining = [goal for goal in goals if goal.get("id") != goal_id]
        if len(remaining) == len(goals):
            return False
        self._write_json(self.goals_file, remaining)
        return True

    # Conversation History API
    def save_chat_message(self, session_id: str, role: str, content: str, source: str = "web"):
        history = self._read_json(self.history_file)
        history.append({
            "session_id": session_id,
            "role": role,
            "content": content,
            "source": source,
            "timestamp": datetime.now().isoformat()
        })
        if len(history) > 500:
            history = history[-500:]
        self._write_json(self.history_file, history)

    def get_chat_history(self, session_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        history = self._read_json(self.history_file)
        filtered = [msg for msg in history if msg.get("session_id") == session_id]
        return filtered[-limit:]

    # Class Schedule API
    def get_schedule(self) -> Dict[str, Any]:
        if self.schedule_file.exists():
            try:
                schedule = json.loads(self.schedule_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError("Schedule data is unreadable.") from exc
            if not isinstance(schedule, dict):
                raise ValueError("Schedule data must be a JSON object.")
            return schedule
        return {}

    def get_day_schedule(self, day_name: Optional[str] = None) -> List[Dict[str, Any]]:
        sched = self.get_schedule()
        days_map = sched.get("schedule", {})
        if not day_name:
            day_name = datetime.now().strftime("%A")
        for d, classes in days_map.items():
            if d.lower() == day_name.lower():
                return classes
        return []

    def format_schedule_summary(self) -> str:
        sched = self.get_schedule()
        section = sched.get("section", "BSCS-VII-A (Shift-II)")
        lines = [f"📅 University Timetable: {section}"]
        days_map = sched.get("schedule", {})
        for day, classes in days_map.items():
            if not classes:
                continue
            lines.append(f"\n*{day}:*")
            for c in classes:
                lines.append(f"  • {c['time']} | {c['subject']} | Room: {c['room']} | Prof: {c['instructor']}")
        return "\n".join(lines)

memory_service = MemoryService()
