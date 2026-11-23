import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.config import settings
from app.services.academic_service import academic_service
from app.services.habit_service import habit_service
from app.services.memory_service import memory_service
from app.services.whatsapp_service import whatsapp_service

logger = logging.getLogger("class_alerts")


class AlertService:
    def __init__(self):
        self.data_dir: Path = settings.DATA_DIR
        self.history_file: Path = self.data_dir / "sent_class_alerts.json"
        self.timezone_name: str = getattr(settings, "TIMEZONE", "Asia/Karachi")
        self.lead_time_minutes: int = 10
        self.active_start_hour: int = 6   # 06:00 AM (Morning Reminder & Start of Day)
        self.active_end_hour: int = 22    # 10:00 PM (Night Reminder & End of Day)
        self.check_minute: int = 50       # Hourly class check at XX:50 (10 mins before XX:00)
        self._running: bool = False
        self._task: Optional[asyncio.Task] = None
        self._sent_keys: set = self._load_history()

    def _get_tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone_name)
        except Exception:
            return ZoneInfo("Asia/Karachi")

    def _load_history(self) -> set:
        if not self.history_file.exists():
            return set()
        try:
            data = json.loads(self.history_file.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(data)
        except Exception as exc:
            logger.warning(f"Could not load alert history: {exc}")
        return set()

    def _save_history(self) -> None:
        try:
            self.history_file.parent.mkdir(parents=True, exist_ok=True)
            temp = self.history_file.with_suffix(".json.tmp")
            history_list = list(self._sent_keys)[-200:]
            temp.write_text(json.dumps(history_list, indent=2), encoding="utf-8")
            temp.replace(self.history_file)
        except Exception as exc:
            logger.error(f"Failed to save alert history: {exc}")

    @staticmethod
    def parse_class_start_time(time_str: str) -> Optional[Tuple[int, int]]:
        """
        Extracts (hour, minute) in 24-hour format from strings like:
        '04:00 PM - 05:00 PM (16:00 - 17:00)' -> (16, 0)
        '02:00 PM - 03:00 PM (14:00 - 15:00)' -> (14, 0)
        """
        if not time_str:
            return None

        match_24 = re.search(r"\((\d{1,2}):(\d{2})", time_str)
        if match_24:
            return int(match_24.group(1)), int(match_24.group(2))

        match_12 = re.search(r"(\d{1,2}):(\d{2})\s*(AM|PM)", time_str, re.IGNORECASE)
        if match_12:
            hour = int(match_12.group(1))
            minute = int(match_12.group(2))
            meridiem = match_12.group(3).upper()
            if meridiem == "PM" and hour < 12:
                hour += 12
            elif meridiem == "AM" and hour == 12:
                hour = 0
            return hour, minute

        return None

    def format_alert_message(self, class_info: Dict[str, Any], minutes_left: int = 10) -> str:
        subject = class_info.get("subject", "Class")
        room = class_info.get("room", "Not specified")
        instructor = class_info.get("instructor", "Not specified")
        time_slot = class_info.get("time", "")
        class_type = class_info.get("type", "Lecture")

        return (
            f"*Class Alert (Starts in {minutes_left} minutes)*\n\n"
            f"*Subject:* {subject}\n"
            f"*Room:* {room}\n"
            f"*Instructor:* {instructor}\n"
            f"*Time:* {time_slot}\n"
            f"*Type:* {class_type}"
        )

    def get_pending_tasks_summary(self) -> Dict[str, List[Dict[str, Any]]]:
        """Collects and categorizes active tasks, assignments, and goals."""
        tasks = memory_service.list_tasks(include_completed=False)
        assignments = academic_service.list_assignments(status="pending")
        goals = memory_service.list_goals(include_completed=False)

        return {
            "tasks": tasks,
            "assignments": assignments,
            "goals": goals,
        }

    def format_morning_reminder(self, current_time: Optional[datetime] = None) -> str:
        now = current_time or datetime.now(self._get_tz())
        day_name = now.strftime("%A")
        today_classes = memory_service.get_day_schedule(day_name)
        data = self.get_pending_tasks_summary()
        tasks = data["tasks"]
        assignments = data["assignments"]
        today_habits = habit_service.get_habits_for_day(day_name=day_name, date_str=now.strftime("%Y-%m-%d"))

        lines = [
            f"*Good Morning Ahmed - Daily Brief (06:00 AM)*\n",
            f"*Today's Schedule ({day_name}, {now.strftime('%d %b')}):*"
        ]

        if today_classes:
            for c in today_classes:
                lines.append(f"• *{c.get('time', '')}* — {c.get('subject', '')} (Room: {c.get('room', 'TBD')})")
        else:
            lines.append("• No university classes scheduled for today.")

        lines.append("\n*Today's Habits:*")
        if today_habits:
            for h in today_habits:
                check = "[x]" if h.get("completed_today") else "[ ]"
                rem = f" (Reminder: {h['reminder_time']})" if h.get("reminder_time") else ""
                lines.append(f"{check} *{h['title']}*{rem} • Streak: {h.get('streak', 0)} days")
        else:
            lines.append("• No habits scheduled for today.")

        lines.append("\n*Active Tasks for This Week:*")
        if tasks:
            for idx, t in enumerate(tasks[:5], start=1):
                due_info = f" (Due: {t['due_date']})" if t.get("due_date") else ""
                lines.append(f"{idx}. [{t.get('priority', 'medium').capitalize()}] {t.get('title', '')}{due_info}")
        else:
            lines.append("• No pending personal tasks.")

        if assignments:
            lines.append("\n*Pending Assignments (GCR / Academic):*")
            for idx, a in enumerate(assignments[:4], start=1):
                due_info = f" (Due: {a['due_date']})" if a.get("due_date") else ""
                lines.append(f"{idx}. {a.get('title', '')}{due_info}")

        lines.append("\n*Action Tip:* Reply 'add task <name>' or 'add habit <name>' to record tasks and habits. Have a productive day.")
        return "\n".join(lines)

    def format_night_reminder(self, current_time: Optional[datetime] = None) -> str:
        now = current_time or datetime.now(self._get_tz())
        tomorrow = now + timedelta(days=1)
        tomorrow_day = tomorrow.strftime("%A")
        tomorrow_classes = memory_service.get_day_schedule(tomorrow_day)

        data = self.get_pending_tasks_summary()
        tasks = data["tasks"]
        assignments = data["assignments"]
        goals = data["goals"]
        today_habits = habit_service.get_habits_for_day(day_name=now.strftime("%A"), date_str=now.strftime("%Y-%m-%d"))

        lines = [
            f"*Night Review & Tomorrow's Plan (10:00 PM)*\n",
            f"*Today's Habit Review:*"
        ]

        if today_habits:
            for h in today_habits:
                status = "Completed" if h.get("completed_today") else "Pending"
                lines.append(f"• *{h['title']}*: {status} (Streak: {h.get('streak', 0)} days)")
        else:
            lines.append("• No habits scheduled for today.")

        lines.append("\n*Pending Tasks (Week & Month):*")
        if tasks:
            for idx, t in enumerate(tasks, start=1):
                due = f" [Due: {t['due_date']}]" if t.get("due_date") else ""
                lines.append(f"{idx}. {t.get('title', '')}{due}")
        else:
            lines.append("• All current tasks completed.")

        if assignments or goals:
            lines.append("\n*Month Milestones & Assignments:*")
            for a in assignments[:3]:
                lines.append(f"• [Assignment] {a.get('title', '')} (Due: {a.get('due_date', 'Soon')})")
            for g in goals[:3]:
                lines.append(f"• [Goal] {g.get('title', '')} (Target: {g.get('target_date', 'Ongoing')})")

        lines.append(f"\n*Tomorrow's University Timetable ({tomorrow_day}):*")
        if tomorrow_classes:
            for c in tomorrow_classes:
                lines.append(f"• *{c.get('time', '')}* — {c.get('subject', '')} | Room: {c.get('room', 'TBD')} | {c.get('instructor', '')}")
        else:
            lines.append("• No classes scheduled for tomorrow.")

        lines.append("\n*Set Tomorrow's Tasks:*")
        lines.append("Reply directly with 'add task <task name>' to schedule tasks for tomorrow.")
        return "\n".join(lines)

    def send_morning_reminder(self, current_time: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        now = current_time or datetime.now(self._get_tz())
        date_str = now.strftime("%Y-%m-%d")
        key = f"{date_str}_morning_reminder"
        if key in self._sent_keys:
            return None

        recipient = getattr(settings, "WHATSAPP_PHONE_NUMBER", None) or "923199463096"
        msg = self.format_morning_reminder(now)
        try:
            res = whatsapp_service.send_message(recipient=recipient, message=msg)
            self._sent_keys.add(key)
            self._save_history()
            logger.info("Morning daily brief delivered successfully.")
            return {"status": "sent", "key": key, "response": res}
        except Exception as exc:
            logger.error(f"Failed to send morning reminder: {exc}")
            return {"status": "failed", "key": key, "error": str(exc)}

    def send_night_reminder(self, current_time: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        now = current_time or datetime.now(self._get_tz())
        date_str = now.strftime("%Y-%m-%d")
        key = f"{date_str}_night_reminder"
        if key in self._sent_keys:
            return None

        recipient = getattr(settings, "WHATSAPP_PHONE_NUMBER", None) or "923199463096"
        msg = self.format_night_reminder(now)
        try:
            res = whatsapp_service.send_message(recipient=recipient, message=msg)
            self._sent_keys.add(key)
            self._save_history()
            logger.info("Night task review delivered successfully.")
            return {"status": "sent", "key": key, "response": res}
        except Exception as exc:
            logger.error(f"Failed to send night reminder: {exc}")
            return {"status": "failed", "key": key, "error": str(exc)}

    def get_next_run_time(self, current_time: Optional[datetime] = None) -> datetime:
        """
        Computes the exact next scheduled event:
        - 06:00 (Morning Reminder)
        - 06:50, 07:50, ..., 21:50 (Hourly Class Checks)
        - 22:00 (Night Reminder)
        - Habit reminder times for today and tomorrow
        """
        now = current_time or datetime.now(self._get_tz())

        candidates = []
        for day_offset in (0, 1):
            base_date = now.date() + timedelta(days=day_offset)
            day_name = (now + timedelta(days=day_offset)).strftime("%A")
            date_str = base_date.strftime("%Y-%m-%d")

            # Retry a failed daily brief twice within its 10-minute delivery window.
            morning_key = f"{date_str}_morning_reminder"
            if morning_key not in self._sent_keys:
                candidates.extend(
                    datetime(base_date.year, base_date.month, base_date.day, 6, minute, 0, tzinfo=self._get_tz())
                    for minute in (0, 5, 10)
                )

            # Hourly XX:50 checks from 06:50 through 21:50
            for h in range(6, 22):
                candidates.append(datetime(base_date.year, base_date.month, base_date.day, h, 50, 0, tzinfo=self._get_tz()))

            night_key = f"{date_str}_night_reminder"
            if night_key not in self._sent_keys:
                candidates.extend(
                    datetime(base_date.year, base_date.month, base_date.day, 22, minute, 0, tzinfo=self._get_tz())
                    for minute in (0, 5, 10)
                )

            # Habit reminder times for that day
            try:
                habits = habit_service.get_habits_for_day(day_name=day_name, date_str=date_str)
                for h in habits:
                    rem = h.get("reminder_time")
                    if rem:
                        rh, rm = [int(v) for v in rem.split(":")]
                        candidates.append(datetime(base_date.year, base_date.month, base_date.day, rh, rm, 0, tzinfo=self._get_tz()))
            except Exception as exc:
                logger.warning(f"Could not load habit reminders for candidate schedule: {exc}")

        candidates.sort()
        for cand in candidates:
            if cand > now:
                return cand

        # Fallback
        return (now + timedelta(hours=1)).replace(minute=50, second=0, microsecond=0)

    def check_and_send_habit_reminders(self, current_time: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """
        Checks today's habits and dispatches proactive reminders for habits matching current time.
        """
        now = current_time or datetime.now(self._get_tz())
        day_name = now.strftime("%A")
        date_str = now.strftime("%Y-%m-%d")
        today_habits = habit_service.get_habits_for_day(day_name=day_name, date_str=date_str)
        if not today_habits:
            return []

        recipient = getattr(settings, "WHATSAPP_PHONE_NUMBER", None) or "923199463096"
        reminders_sent = []

        for h in today_habits:
            if h.get("completed_today"):
                continue
            rem_time = h.get("reminder_time")
            if not rem_time:
                continue

            try:
                rh, rm = [int(v) for v in rem_time.split(":")]
            except Exception:
                continue

            target_dt = now.replace(hour=rh, minute=rm, second=0, microsecond=0)
            diff_seconds = abs((now - target_dt).total_seconds())

            # If within 3 minutes of reminder time (180s)
            if diff_seconds <= 180:
                alert_key = f"{date_str}_habit_{h['id']}_reminder"
                if alert_key in self._sent_keys:
                    continue

                reminder_text = (
                    f"*Habit Reminder*\n\n"
                    f"Time for *{h['title']}*.\n"
                    f"Current Streak: {h.get('streak', 0)} days.\n"
                    f"Reply '{h['title']} done' once completed."
                )

                try:
                    res = whatsapp_service.send_message(recipient=recipient, message=reminder_text)
                    self._sent_keys.add(alert_key)
                    self._save_history()
                    reminders_sent.append({
                        "key": alert_key,
                        "habit_id": h["id"],
                        "title": h["title"],
                        "status": "sent",
                        "response": res,
                    })
                    logger.info(f"Habit reminder delivered for {h['title']}")
                except Exception as exc:
                    logger.error(f"Failed to send habit reminder for {h['title']}: {exc}")
                    reminders_sent.append({
                        "key": alert_key,
                        "habit_id": h["id"],
                        "title": h["title"],
                        "status": "failed",
                        "error": str(exc),
                    })

        return reminders_sent

    def check_and_send_alerts(self, current_time: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """
        Checks today's classes and sends alerts for classes starting within 10 minutes.
        """
        now = current_time or datetime.now(self._get_tz())
        day_name = now.strftime("%A")
        today_classes = memory_service.get_day_schedule(day_name)
        if not today_classes:
            return []

        recipient = getattr(settings, "WHATSAPP_PHONE_NUMBER", None) or "923199463096"
        alerts_sent = []

        for c in today_classes:
            start = self.parse_class_start_time(c.get("time", ""))
            if not start:
                continue

            hour, minute = start
            class_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            diff_seconds = (class_dt - now).total_seconds()

            # Window: Class starts within 10 minutes (with 45s grace) and hasn't started yet
            if 0 < diff_seconds <= (self.lead_time_minutes * 60 + 45):
                alert_key = f"{now.strftime('%Y-%m-%d')}_{c.get('subject')}_{hour:02d}:{minute:02d}"
                if alert_key in self._sent_keys:
                    continue

                minutes_until_start = max(1, int(round(diff_seconds / 60.0)))
                alert_text = self.format_alert_message(c, minutes_left=minutes_until_start)

                try:
                    res = whatsapp_service.send_message(recipient=recipient, message=alert_text)
                    self._sent_keys.add(alert_key)
                    self._save_history()
                    alerts_sent.append({
                        "key": alert_key,
                        "subject": c.get("subject"),
                        "time": c.get("time"),
                        "room": c.get("room"),
                        "instructor": c.get("instructor"),
                        "status": "sent",
                        "response": res
                    })
                    logger.info(f"Class alert delivered for {c.get('subject')}")
                except Exception as exc:
                    logger.error(f"Failed to send class alert for {c.get('subject')}: {exc}")
                    alerts_sent.append({
                        "key": alert_key,
                        "subject": c.get("subject"),
                        "status": "failed",
                        "error": str(exc)
                    })

        return alerts_sent

    async def start_alert_loop(self):
        """
        Runs precision scheduled checks at:
        - 06:00 AM (Morning Daily Brief)
        - XX:50 (10-minute prior class alert)
        - 10:00 PM (Night Task Review & Tomorrow Plan)
        - Scheduled habit reminder times
        """
        self._running = True
        logger.info(
            f"Class, habit, and daily reminder scheduler active (Morning: 06:00 AM, Classes: XX:50, Night: 10:00 PM, TZ: {self.timezone_name})."
        )

        # Boot catch-up check
        try:
            self.check_and_send_alerts()
            self.check_and_send_habit_reminders()
        except Exception as exc:
            logger.error(f"Error during boot catch-up check: {exc}")

        while self._running:
            now = datetime.now(self._get_tz())
            next_run = self.get_next_run_time(now)
            sleep_seconds = max(2.0, (next_run - now).total_seconds())

            logger.info(
                f"Scheduler next event: {next_run.strftime('%Y-%m-%d %I:%M %p')} "
                f"(sleeping for {int(sleep_seconds // 60)}m {int(sleep_seconds % 60)}s)"
            )

            try:
                await asyncio.sleep(sleep_seconds)
            except asyncio.CancelledError:
                break

            if not self._running:
                break

            # Woke up at target time: determine which event to fire
            wake_now = datetime.now(self._get_tz())
            try:
                # 06:00 AM window
                if wake_now.hour == 6 and wake_now.minute <= 10:
                    self.send_morning_reminder(wake_now)

                # 10:00 PM window
                elif wake_now.hour == 22 and wake_now.minute <= 10:
                    self.send_night_reminder(wake_now)

                # Hourly XX:50 class alert
                if wake_now.minute >= 48 and wake_now.minute <= 52:
                    self.check_and_send_alerts(wake_now)

                # Habit reminders
                self.check_and_send_habit_reminders(wake_now)

            except Exception as exc:
                logger.error(f"Error in scheduler event execution: {exc}", exc_info=True)

    def stop_alert_loop(self):
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()


alert_service = AlertService()
