import json
import logging
import re
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional
import requests

from app.config import settings

logger = logging.getLogger("habit_service")

ALL_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
WEEKENDS = ["Saturday", "Sunday"]

DAY_NAME_MAP = {
    "mon": "Monday",
    "monday": "Monday",
    "tue": "Tuesday",
    "tues": "Tuesday",
    "tuesday": "Tuesday",
    "wed": "Wednesday",
    "wednesday": "Wednesday",
    "thu": "Thursday",
    "thur": "Thursday",
    "thurs": "Thursday",
    "thursday": "Thursday",
    "fri": "Friday",
    "friday": "Friday",
    "sat": "Saturday",
    "saturday": "Saturday",
    "sun": "Sunday",
    "sunday": "Sunday",
}


class HabitService:
    def __init__(self):
        self.data_dir: Path = settings.DATA_DIR
        self.habits_file: Path = self.data_dir / "habits.json"
        self.logs_file: Path = self.data_dir / "habit_logs.json"
        self.expense_config_file: Path = self.data_dir / "expense_config.json"
        self._init_files()

    def _init_files(self):
        if not self.habits_file.exists():
            self.habits_file.write_text("[]", encoding="utf-8")
        if not self.logs_file.exists():
            self.logs_file.write_text("[]", encoding="utf-8")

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

    def _get_webhook_url(self) -> Optional[str]:
        if not self.expense_config_file.exists():
            return None
        try:
            cfg = json.loads(self.expense_config_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(cfg, dict):
            return None
        return cfg.get("google_sheet_webhook")

    def _sync_to_google_sheet(self, payload: Dict[str, Any]) -> bool:
        """Sends habit definitions or completions to the Google Sheets webhook."""
        try:
            webhook_url = self._get_webhook_url()
            if not webhook_url:
                return False
            res = requests.post(
                webhook_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=6,
            )
            if not res.ok:
                return False
            try:
                data = res.json()
                return isinstance(data, dict) and data.get("status") == "success"
            except ValueError:
                return False
        except Exception as exc:
            logger.warning(f"Google Sheets habit sync failed: {exc}")
            return False

    @staticmethod
    def parse_days(days_input: Any) -> List[str]:
        """
        Parses various day representations into full day names:
        - 'daily', 'everyday', 'all' -> all 7 days
        - 'weekdays' -> Mon-Fri
        - 'weekends' -> Sat, Sun
        - 'mon wed fri' or ['Mon', 'Wed', 'Fri'] -> ['Monday', 'Wednesday', 'Friday']
        """
        if not days_input:
            return list(ALL_DAYS)

        if isinstance(days_input, list):
            joined = " ".join(str(d) for d in days_input)
        else:
            joined = str(days_input)

        raw = joined.strip().lower()
        if re.search(r"\b(?:daily|everyday|every\s+day|all\s+days?|7\s+days?)\b", raw):
            return list(ALL_DAYS)

        found_days = []
        if re.search(r"\bweekdays?\b|\bwork\s*days?\b", raw):
            found_days.extend(WEEKDAYS)
        if re.search(r"\bweekends?\b", raw):
            found_days.extend(WEEKENDS)

        # Tokenize by commas, spaces, slashes
        tokens = re.split(r"[\s,;/&]+", raw)
        for t in tokens:
            cleaned = t.strip().lower()
            if cleaned in DAY_NAME_MAP:
                full_name = DAY_NAME_MAP[cleaned]
                if full_name not in found_days:
                    found_days.append(full_name)

        if not found_days:
            return list(ALL_DAYS)

        # Preserve standard calendar order
        return [d for d in ALL_DAYS if d in found_days]

    @staticmethod
    def parse_reminder_time(time_input: Any) -> Optional[str]:
        """
        Parses time into 24h 'HH:MM' string:
        - '07:00', '7:00', '7am', '7:00 AM' -> '07:00'
        - '18:00', '6pm', '6:00 PM' -> '18:00'
        - 'none', 'skip', empty -> None
        """
        if not time_input:
            return None
        raw = str(time_input).strip().lower()
        if re.search(r"\b(?:none|skip|no\s+reminder|cancel|off|false)\b", raw):
            return None

        # 24-hour match: 18:30 or 07:00
        match_24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", raw)
        if match_24 and not re.search(r"\b(am|pm)\b", raw):
            h = int(match_24.group(1))
            m = int(match_24.group(2))
            return f"{h:02d}:{m:02d}"

        # 12-hour match: 7:00 pm, 7pm, 7 am
        match_12 = re.search(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b", raw)
        if match_12:
            h = int(match_12.group(1))
            m = int(match_12.group(2) or 0)
            meridiem = match_12.group(3).lower()
            if meridiem == "pm" and h < 12:
                h += 12
            elif meridiem == "am" and h == 12:
                h = 0
            return f"{h:02d}:{m:02d}"

        return None

    def add_habit(
        self,
        title: str,
        days: Optional[Any] = None,
        reminder_time: Optional[Any] = None
    ) -> Dict[str, Any]:
        title = title.strip()
        if not title:
            raise ValueError("A habit title cannot be empty.")
        if len(title) > 200:
            raise ValueError("A habit title cannot exceed 200 characters.")

        normalized_days = self.parse_days(days)
        normalized_time = self.parse_reminder_time(reminder_time)

        habits = self._read_json(self.habits_file)
        new_id = (max([h.get("id", 0) for h in habits]) + 1) if habits else 1

        habit = {
            "id": new_id,
            "title": title,
            "days": normalized_days,
            "reminder_time": normalized_time,
            "streak": 0,
            "created_at": datetime.now().isoformat(),
            "synced_to_sheet": False,
        }

        # Attempt sheet sync
        sheet_payload = {
            "action": "habit",
            "habit_id": new_id,
            "title": title,
            "days": ", ".join(normalized_days),
            "reminder_time": normalized_time or "None",
            "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "status": "Active"
        }
        habit["synced_to_sheet"] = self._sync_to_google_sheet(sheet_payload)

        habits.append(habit)
        self._write_json(self.habits_file, habits)
        return habit

    def get_habit(self, habit_id: int) -> Optional[Dict[str, Any]]:
        habits = self._read_json(self.habits_file)
        for h in habits:
            if h.get("id") == habit_id:
                h["streak"] = self.calculate_streak(h["id"])
                return h
        return None

    def find_habit_by_title(self, query: str) -> Optional[Dict[str, Any]]:
        query_clean = query.strip().lower()
        if not query_clean:
            return None
        habits = self._read_json(self.habits_file)

        # 1. Exact match
        for h in habits:
            if h.get("title", "").strip().lower() == query_clean:
                h["streak"] = self.calculate_streak(h["id"])
                return h

        # 2. Substring match
        for h in habits:
            title_lower = h.get("title", "").strip().lower()
            if query_clean in title_lower or title_lower in query_clean:
                h["streak"] = self.calculate_streak(h["id"])
                return h

        return None

    def list_habits(self) -> List[Dict[str, Any]]:
        habits = self._read_json(self.habits_file)
        for h in habits:
            h["streak"] = self.calculate_streak(h["id"])
        return habits

    def delete_habit(self, habit_id: int) -> bool:
        habits = self._read_json(self.habits_file)
        new_habits = [h for h in habits if h.get("id") != habit_id]
        if len(new_habits) != len(habits):
            self._write_json(self.habits_file, new_habits)
            return True
        return False

    def log_habit(
        self,
        title_or_id: Any,
        date_str: Optional[str] = None,
        completed: bool = True
    ) -> Dict[str, Any]:
        """
        Marks a habit completed for a given date (defaults to today).
        Updates and returns the habit record with the current streak.
        """
        if isinstance(title_or_id, int):
            habit = self.get_habit(title_or_id)
        else:
            habit = self.find_habit_by_title(str(title_or_id))

        if not habit:
            raise ValueError(f"Habit not found: '{title_or_id}'")

        target_date = date_str or datetime.now().strftime("%Y-%m-%d")
        logs = self._read_json(self.logs_file)

        # Check if already logged for this date
        existing = next((l for l in logs if l.get("habit_id") == habit["id"] and l.get("date") == target_date), None)
        if existing:
            existing["completed"] = completed
            existing["completed_at"] = datetime.now().isoformat()
        else:
            logs.append({
                "habit_id": habit["id"],
                "title": habit["title"],
                "date": target_date,
                "completed": completed,
                "completed_at": datetime.now().isoformat()
            })

        self._write_json(self.logs_file, logs)

        # Recalculate streak
        streak = self.calculate_streak(habit["id"], as_of_date=target_date)
        habit["streak"] = streak

        # Update streak in habits file
        habits = self._read_json(self.habits_file)
        for h in habits:
            if h.get("id") == habit["id"]:
                h["streak"] = streak
                break
        self._write_json(self.habits_file, habits)

        # Sync log to Google Sheet
        sheet_payload = {
            "action": "habit_log",
            "habit_id": habit["id"],
            "title": habit["title"],
            "date": target_date,
            "status": "Completed" if completed else "Missed",
            "streak": streak
        }
        self._sync_to_google_sheet(sheet_payload)

        return habit

    def calculate_streak(self, habit_id: int, as_of_date: Optional[str] = None) -> int:
        """
        Calculates consecutive scheduled days completed up to as_of_date.
        If today hasn't been completed yet, checks starting from yesterday.
        """
        habits = self._read_json(self.habits_file)
        habit = next((h for h in habits if h.get("id") == habit_id), None)
        if not habit:
            return 0

        scheduled_days = set(habit.get("days", ALL_DAYS))
        logs = self._read_json(self.logs_file)
        completed_dates = {
            l.get("date") for l in logs
            if l.get("habit_id") == habit_id and l.get("completed")
        }

        if as_of_date:
            curr = datetime.strptime(as_of_date, "%Y-%m-%d").date()
        else:
            curr = date.today()

        streak = 0
        curr_str = curr.strftime("%Y-%m-%d")

        # If today is completed, start streak from today
        if curr_str in completed_dates:
            streak += 1
            curr -= timedelta(days=1)
        else:
            # If today was a scheduled day but not completed yet, check if yesterday was done
            curr -= timedelta(days=1)

        # Count consecutive past scheduled days
        for _ in range(365):
            day_name = curr.strftime("%A")
            if day_name in scheduled_days:
                date_key = curr.strftime("%Y-%m-%d")
                if date_key in completed_dates:
                    streak += 1
                else:
                    break
            curr -= timedelta(days=1)

        return streak

    def get_habits_for_day(
        self,
        day_name: Optional[str] = None,
        date_str: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Returns all habits scheduled for the given day, with their completion status.
        """
        if not date_str:
            date_str = datetime.now().strftime("%Y-%m-%d")
        if not day_name:
            day_name = datetime.strptime(date_str, "%Y-%m-%d").strftime("%A")

        habits = self.list_habits()
        logs = self._read_json(self.logs_file)
        completed_today_ids = {
            l.get("habit_id") for l in logs
            if l.get("date") == date_str and l.get("completed")
        }

        results = []
        for h in habits:
            if day_name in h.get("days", []):
                h_copy = dict(h)
                h_copy["completed_today"] = h["id"] in completed_today_ids
                results.append(h_copy)

        return results


habit_service = HabitService()
