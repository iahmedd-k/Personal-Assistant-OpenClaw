import unittest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock
from zoneinfo import ZoneInfo

from app.services.alert_service import AlertService


class TestAlertService(unittest.TestCase):
    def setUp(self):
        self.service = AlertService()
        self.service._sent_keys = set()

    def test_parse_class_start_time_parentheses_24h(self):
        parsed = self.service.parse_class_start_time("04:00 PM - 05:00 PM (16:00 - 17:00)")
        self.assertEqual(parsed, (16, 0))

        parsed_lab = self.service.parse_class_start_time("06:00 PM - 09:00 PM (18:00 - 21:00)")
        self.assertEqual(parsed_lab, (18, 0))

        parsed_morn = self.service.parse_class_start_time("08:30 AM - 10:00 AM (08:30 - 10:00)")
        self.assertEqual(parsed_morn, (8, 30))

    def test_parse_class_start_time_standard_12h(self):
        parsed = self.service.parse_class_start_time("02:00 PM - 03:00 PM")
        self.assertEqual(parsed, (14, 0))

        parsed_am = self.service.parse_class_start_time("09:15 AM - 10:45 AM")
        self.assertEqual(parsed_am, (9, 15))

        self.assertIsNone(self.service.parse_class_start_time(""))
        self.assertIsNone(self.service.parse_class_start_time(None))

    def test_get_next_run_time_schedule_points(self):
        tz = ZoneInfo("Asia/Karachi")

        # 1. At 03:00 AM -> next check is 06:00 AM today (Morning Reminder)
        current = datetime(2026, 11, 23, 3, 0, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 6, 0, 0, tzinfo=tz))

        # 2. At 06:00 AM -> retry the daily brief at 06:05 if the first send fails
        current = datetime(2026, 11, 23, 6, 0, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 6, 5, 0, tzinfo=tz))

        # 3. At 14:15 PM -> next check is 14:50 PM today
        current = datetime(2026, 11, 23, 14, 15, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 14, 50, 0, tzinfo=tz))

        # 4. At 21:40 PM -> next check is 21:50 PM today
        current = datetime(2026, 11, 23, 21, 40, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 21, 50, 0, tzinfo=tz))

        # 5. At 21:55 PM -> next check is 22:00 PM today (Night Reminder)
        current = datetime(2026, 11, 23, 21, 55, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 22, 0, 0, tzinfo=tz))

        # 6. At 22:15 PM -> next check is 06:00 AM tomorrow (Morning Reminder)
        current = datetime(2026, 11, 23, 22, 15, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 24, 6, 0, 0, tzinfo=tz))

    def test_daily_reminders_retry_twice_when_not_recorded_as_sent(self):
        tz = ZoneInfo("Asia/Karachi")
        morning = datetime(2026, 11, 23, 6, 5, 0, tzinfo=tz)
        self.assertEqual(
            self.service.get_next_run_time(morning),
            datetime(2026, 11, 23, 6, 10, 0, tzinfo=tz),
        )

        self.service._sent_keys.add("2026-11-23_morning_reminder")
        self.assertEqual(
            self.service.get_next_run_time(datetime(2026, 11, 23, 6, 5, tzinfo=tz)),
            datetime(2026, 11, 23, 6, 50, tzinfo=tz),
        )

        night = datetime(2026, 11, 23, 22, 5, 0, tzinfo=tz)
        self.assertEqual(
            self.service.get_next_run_time(night),
            datetime(2026, 11, 23, 22, 10, 0, tzinfo=tz),
        )

    @patch(
        "app.services.alert_service.whatsapp_service.send_message",
        side_effect=RuntimeError("bridge down"),
    )
    def test_failed_morning_brief_stays_retryable(self, mock_send):
        tz = ZoneInfo("Asia/Karachi")
        now = datetime(2026, 11, 23, 6, 0, 0, tzinfo=tz)
        with patch.object(self.service, "format_morning_reminder", return_value="brief"):
            result = self.service.send_morning_reminder(now)

        self.assertEqual(result["status"], "failed")
        self.assertNotIn("2026-11-23_morning_reminder", self.service._sent_keys)
        self.assertEqual(
            self.service.get_next_run_time(now),
            datetime(2026, 11, 23, 6, 5, 0, tzinfo=tz),
        )
        mock_send.assert_called_once()

    def test_format_alert_message(self):
        class_info = {
            "subject": "Parallel and Distributed Computing (CS426)",
            "instructor": "CS-Dr. Saeed Akbar",
            "room": "C-305 (Shift-II)",
            "time": "04:00 PM - 05:00 PM (16:00 - 17:00)",
            "type": "Theory"
        }
        msg = self.service.format_alert_message(class_info, minutes_left=10)
        self.assertIn("Class Alert (Starts in 10 minutes)", msg)
        self.assertIn("Parallel and Distributed Computing (CS426)", msg)
        self.assertIn("C-305 (Shift-II)", msg)
        self.assertIn("CS-Dr. Saeed Akbar", msg)

    @patch("app.services.alert_service.memory_service.get_day_schedule")
    @patch("app.services.alert_service.memory_service.list_tasks")
    @patch("app.services.alert_service.academic_service.list_assignments")
    def test_format_morning_reminder(self, mock_assign, mock_tasks, mock_classes):
        mock_classes.return_value = [
            {"time": "04:00 PM - 05:00 PM", "subject": "PDC", "room": "C-305"}
        ]
        mock_tasks.return_value = [
            {"title": "Submit assignment", "priority": "high", "due_date": "2026-11-23"}
        ]
        mock_assign.return_value = []

        tz = ZoneInfo("Asia/Karachi")
        now = datetime(2026, 11, 23, 6, 0, 0, tzinfo=tz)
        msg = self.service.format_morning_reminder(now)

        self.assertIn("Daily Brief (06:00 AM)", msg)
        self.assertIn("PDC", msg)
        self.assertIn("Submit assignment", msg)
        self.assertIn("add task", msg)

    @patch("app.services.alert_service.memory_service.get_day_schedule")
    @patch("app.services.alert_service.memory_service.list_tasks")
    @patch("app.services.alert_service.memory_service.list_goals")
    @patch("app.services.alert_service.academic_service.list_assignments")
    def test_format_night_reminder(self, mock_assign, mock_goals, mock_tasks, mock_classes):
        mock_classes.return_value = [
            {"time": "12:00 PM - 01:00 PM", "subject": "COAL Theory", "room": "C-202", "instructor": "Mr. Arshad"}
        ]
        mock_tasks.return_value = [
            {"title": "Review lecture slides", "due_date": "End of week"}
        ]
        mock_goals.return_value = []
        mock_assign.return_value = []

        tz = ZoneInfo("Asia/Karachi")
        now = datetime(2026, 11, 23, 22, 0, 0, tzinfo=tz)
        msg = self.service.format_night_reminder(now)

        self.assertIn("Night Review & Tomorrow's Plan (10:00 PM)", msg)
        self.assertIn("Review lecture slides", msg)
        self.assertIn("COAL Theory", msg)
        self.assertIn("Set Tomorrow's Tasks", msg)

    @patch("app.services.alert_service.whatsapp_service.send_message")
    def test_send_morning_and_night_reminders_deduplicate(self, mock_send):
        mock_send.return_value = {"success": True}
        tz = ZoneInfo("Asia/Karachi")
        morning_now = datetime(2026, 11, 23, 6, 0, 0, tzinfo=tz)

        # First morning send
        res1 = self.service.send_morning_reminder(morning_now)
        self.assertIsNotNone(res1)
        self.assertEqual(res1["status"], "sent")
        mock_send.assert_called_once()

        # Duplicate morning send on same date
        mock_send.reset_mock()
        res2 = self.service.send_morning_reminder(morning_now)
        self.assertIsNone(res2)
        mock_send.assert_not_called()

        # Night send
        night_now = datetime(2026, 11, 23, 22, 0, 0, tzinfo=tz)
        res_night1 = self.service.send_night_reminder(night_now)
        self.assertIsNotNone(res_night1)
        self.assertEqual(res_night1["status"], "sent")
        mock_send.assert_called_once()

        # Duplicate night send
        mock_send.reset_mock()
        res_night2 = self.service.send_night_reminder(night_now)
        self.assertIsNone(res_night2)
        mock_send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
