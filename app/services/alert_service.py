import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.config import settings
from app.services.memory_service import memory_service
from app.services.whatsapp_service import whatsapp_service

logger = logging.getLogger("class_alerts")


class AlertService:
    def __init__(self):
        self.data_dir: Path = settings.DATA_DIR
        self.history_file: Path = self.data_dir / "sent_class_alerts.json"
        self.timezone_name: str = getattr(settings, "TIMEZONE", "Asia/Karachi")
        self.lead_time_minutes: int = 10
        self.active_start_hour: int = 6   # 06:00 AM
        self.active_end_hour: int = 22    # 10:00 PM
        self.check_minute: int = 50       # Run at XX:50 (10 mins before XX:00)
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
            f"🔔 *Class Alert (Starts in {minutes_left} minutes)*\n\n"
            f"📚 *Subject:* {subject}\n"
            f"🏛 *Room:* {room}\n"
            f"👨‍🏫 *Instructor:* {instructor}\n"
            f"⏰ *Time:* {time_slot}\n"
            f"📋 *Type:* {class_type}"
        )

    def get_next_run_time(self, current_time: Optional[datetime] = None) -> datetime:
        """
        Computes the next XX:50 check time between 06:00 AM and 10:00 PM.
        If it's past 09:50 PM, schedules for tomorrow at 06:50 AM.
        """
        now = current_time or datetime.now(self._get_tz())

        # If before 06:50 AM today
        if now.hour < self.active_start_hour or (now.hour == self.active_start_hour and now.minute < self.check_minute):
            return now.replace(hour=self.active_start_hour, minute=self.check_minute, second=0, microsecond=0)

        # If at or after 09:50 PM (21:50) today, sleep until 06:50 AM tomorrow
        last_check_hour = self.active_end_hour - 1  # 21:50
        if now.hour > last_check_hour or (now.hour == last_check_hour and now.minute >= self.check_minute):
            tomorrow = now + timedelta(days=1)
            return tomorrow.replace(hour=self.active_start_hour, minute=self.check_minute, second=0, microsecond=0)

        # Daytime (between 06:50 AM and 21:50 PM)
        if now.minute < self.check_minute:
            return now.replace(minute=self.check_minute, second=0, microsecond=0)
        else:
            next_hour = now + timedelta(hours=1)
            return next_hour.replace(minute=self.check_minute, second=0, microsecond=0)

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
        Runs precision scheduled checks at XX:50 between 06:00 AM and 10:00 PM.
        Zero tight loops or 30-second spinning.
        """
        self._running = True
        logger.info(
            f"Class alert scheduler active (Hours: {self.active_start_hour}:00 to {self.active_end_hour}:00, "
            f"Run at minute :{self.check_minute}, TZ: {self.timezone_name})."
        )

        # Initial catch-up check on boot
        try:
            self.check_and_send_alerts()
        except Exception as exc:
            logger.error(f"Error during boot catch-up check: {exc}")

        while self._running:
            now = datetime.now(self._get_tz())
            next_run = self.get_next_run_time(now)
            sleep_seconds = max(2.0, (next_run - now).total_seconds())

            logger.info(
                f"Class alert scheduled next for {next_run.strftime('%Y-%m-%d %I:%M %p')} "
                f"(sleeping for {int(sleep_seconds // 60)}m {int(sleep_seconds % 60)}s)"
            )

            try:
                await asyncio.sleep(sleep_seconds)
            except asyncio.CancelledError:
                break

            if not self._running:
                break

            # Woke up at target time: execute alert check
            try:
                self.check_and_send_alerts()
            except Exception as exc:
                logger.error(f"Error in class alert run: {exc}", exc_info=True)

    def stop_alert_loop(self):
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()


alert_service = AlertService()
