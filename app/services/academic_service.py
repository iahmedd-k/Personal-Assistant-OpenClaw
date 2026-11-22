import json
from datetime import datetime
from typing import List, Dict, Any, Optional

from app.config import settings

class AcademicService:
    def __init__(self):
        self.data_dir = settings.DATA_DIR
        self.assignments_file = self.data_dir / "assignments.json"
        self._init_files()

    def _init_files(self):
        if not self.assignments_file.exists():
            self.assignments_file.write_text("[]", encoding="utf-8")

    def _read_assignments(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.assignments_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Unable to read valid assignments data.") from exc
        if not isinstance(data, list):
            raise ValueError("Invalid assignments data: expected a JSON list.")
        return data

    def _write_assignments(self, data: List[Dict[str, Any]]):
        temp_file = self.assignments_file.with_suffix(".json.tmp")
        temp_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        temp_file.replace(self.assignments_file)

    def list_assignments(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._read_assignments()
        if status:
            return [a for a in items if a.get("status", "").lower() == status.lower()]
        return items

    def add_assignment(
        self,
        title: str,
        course: str = "General",
        due_date: Optional[str] = None,
        priority: str = "medium",
        description: str = "",
        source: str = "Manual / Chat"
    ) -> Dict[str, Any]:
        items = self._read_assignments()
        new_item = {
            "id": max((item.get("id", 0) for item in items), default=0) + 1,
            "title": title,
            "course": course,
            "due_date": due_date,
            "status": "pending",
            "priority": priority,
            "description": description,
            "source": source,
            "created_at": datetime.now().isoformat()
        }
        items.append(new_item)
        self._write_assignments(items)
        return new_item

    def toggle_assignment(self, assignment_id: int) -> Optional[Dict[str, Any]]:
        items = self._read_assignments()
        item = next((assignment for assignment in items if assignment.get("id") == assignment_id), None)
        if not item:
            return None
        next_status = "pending" if item.get("status", "").lower() != "pending" else "submitted"
        return self.set_assignment_status(assignment_id, next_status)

    def set_assignment_status(self, assignment_id: int, status: str) -> Optional[Dict[str, Any]]:
        normalized_status = status.strip().lower()
        if normalized_status not in {"pending", "submitted"}:
            raise ValueError("Assignment status must be pending or submitted.")
        items = self._read_assignments()
        for a in items:
            if a.get("id") == assignment_id:
                a["status"] = normalized_status
                self._write_assignments(items)
                return a
        return None

    def delete_assignment(self, assignment_id: int) -> bool:
        items = self._read_assignments()
        filtered = [a for a in items if a.get("id") != assignment_id]
        if len(filtered) != len(items):
            self._write_assignments(filtered)
            return True
        return False

    def sync_ical_calendar(self, ical_url: str) -> Dict[str, Any]:
        """Fetches and parses Google Classroom or University iCal feed (.ics)."""
        import urllib.request
        try:
            req = urllib.request.Request(ical_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as res:
                content = res.read().decode("utf-8", errors="ignore")
            
            events = []
            current_event = {}
            in_event = False
            for line in content.splitlines():
                line = line.strip()
                if line == "BEGIN:VEVENT":
                    in_event = True
                    current_event = {}
                elif line == "END:VEVENT":
                    in_event = False
                    if "SUMMARY" in current_event:
                        events.append(current_event)
                elif in_event and ":" in line:
                    key, val = line.split(":", 1)
                    key = key.split(";")[0]
                    current_event[key] = val

            added_count = 0
            items = self._read_assignments()
            for ev in events:
                summary = ev.get("SUMMARY", "").replace("\\,", ",")
                due_raw = ev.get("DTEND") or ev.get("DTSTART") or ""
                due_formatted = due_raw
                if len(due_raw) >= 8:
                    due_formatted = f"{due_raw[:4]}-{due_raw[4:6]}-{due_raw[6:8]}"
                    if "T" in due_raw and len(due_raw) >= 15:
                        t_part = due_raw.split("T")[1][:6]
                        due_formatted += f" {t_part[:2]}:{t_part[2:4]}"
                
                # Check duplicate
                if not any(a.get("title") == summary for a in items):
                    self.add_assignment(
                        title=summary,
                        course="Google Classroom",
                        due_date=due_formatted,
                        priority="high",
                        source="Google Classroom Feed"
                    )
                    added_count += 1

            return {"success": True, "events_found": len(events), "added": added_count}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def format_academic_summary(self) -> str:
        assignments = self.list_assignments(status="pending")
        if not assignments:
            return "No pending assignments or homework right now."
        lines = ["🎓 Active University Assignments & Deadlines:"]
        for a in assignments:
            lines.append(f"• [{a.get('course', 'Course')}] {a.get('title')} | Due: {a.get('due_date')} | Priority: {a.get('priority', 'normal')}")
        return "\n".join(lines)

academic_service = AcademicService()
