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
        # Format in class_schedule.json: "04:00 PM - 05:00 PM (16:00 - 17:00)"
        parsed = self.service.parse_class_start_time("04:00 PM - 05:00 PM (16:00 - 17:00)")
        self.assertEqual(parsed, (16, 0))

        parsed_lab = self.service.parse_class_start_time("06:00 PM - 09:00 PM (18:00 - 21:00)")
        self.assertEqual(parsed_lab, (18, 0))

        parsed_morn = self.service.parse_class_start_time("08:30 AM - 10:00 AM (08:30 - 10:00)")
        self.assertEqual(parsed_morn, (8, 30))

    def test_parse_class_start_time_standard_12h(self):
        # 12-hour without parentheses
        parsed = self.service.parse_class_start_time("02:00 PM - 03:00 PM")
        self.assertEqual(parsed, (14, 0))

        parsed_am = self.service.parse_class_start_time("09:15 AM - 10:45 AM")
        self.assertEqual(parsed_am, (9, 15))

        self.assertIsNone(self.service.parse_class_start_time(""))
        self.assertIsNone(self.service.parse_class_start_time(None))

    def test_get_next_run_time_daytime_before_50(self):
        tz = ZoneInfo("Asia/Karachi")
        # At 14:15 -> next check should be 14:50 today
        current = datetime(2026, 11, 23, 14, 15, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 14, 50, 0, tzinfo=tz))

    def test_get_next_run_time_daytime_after_50(self):
        tz = ZoneInfo("Asia/Karachi")
        # At 14:55 -> next check should be 15:50 today
        current = datetime(2026, 11, 23, 14, 55, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 15, 50, 0, tzinfo=tz))

    def test_get_next_run_time_early_morning(self):
        tz = ZoneInfo("Asia/Karachi")
        # At 03:00 AM -> next check should be 06:50 AM today
        current = datetime(2026, 11, 23, 3, 0, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 23, 6, 50, 0, tzinfo=tz))

    def test_get_next_run_time_night_after_cutoff(self):
        tz = ZoneInfo("Asia/Karachi")
        # At 22:30 (10:30 PM) -> next check should be 06:50 AM tomorrow
        current = datetime(2026, 11, 23, 22, 30, 0, tzinfo=tz)
        next_run = self.service.get_next_run_time(current)
        self.assertEqual(next_run, datetime(2026, 11, 24, 6, 50, 0, tzinfo=tz))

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
        self.assertIn("04:00 PM - 05:00 PM (16:00 - 17:00)", msg)
        self.assertIn("Theory", msg)

    @patch("app.services.alert_service.whatsapp_service.send_message")
    @patch("app.services.alert_service.memory_service.get_day_schedule")
    def test_check_and_send_alerts_triggers_at_10_minutes(self, mock_sched, mock_send):
        mock_send.return_value = {"success": True, "message_id": "test_id"}

        tz = ZoneInfo("Asia/Karachi")
        # Class at 16:00
        mock_sched.return_value = [
            {
                "subject": "Deep Learning (CS455)",
                "instructor": "CS Mr. Mohabbat Ali",
                "room": "C-204 (Shift-II)",
                "time": "04:00 PM - 05:00 PM (16:00 - 17:00)",
                "type": "Theory"
            }
        ]

        # Current time is 15:50 (exactly 10 minutes before 16:00)
        test_now = datetime(2026, 11, 23, 15, 50, 0, tzinfo=tz)

        alerts = self.service.check_and_send_alerts(current_time=test_now)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["subject"], "Deep Learning (CS455)")
        self.assertEqual(alerts[0]["status"], "sent")
        mock_send.assert_called_once()

        # Check deduplication: calling again must not send a second alert
        mock_send.reset_mock()
        alerts_second = self.service.check_and_send_alerts(current_time=test_now)
        self.assertEqual(len(alerts_second), 0)
        mock_send.assert_not_called()

    @patch("app.services.alert_service.whatsapp_service.send_message")
    @patch("app.services.alert_service.memory_service.get_day_schedule")
    def test_check_and_send_alerts_ignores_far_future_and_past(self, mock_sched, mock_send):
        tz = ZoneInfo("Asia/Karachi")
        # Class at 16:00
        mock_sched.return_value = [
            {
                "subject": "Professional Practices (CS470)",
                "instructor": "CS-Mr. Qadeer Yaseen",
                "room": "C-305 (Shift-II)",
                "time": "04:00 PM - 05:00 PM (16:00 - 17:00)",
                "type": "Theory"
            }
        ]

        # 1 hour before class (15:00) -> too early
        too_early = datetime(2026, 11, 23, 15, 0, 0, tzinfo=tz)
        alerts_early = self.service.check_and_send_alerts(current_time=too_early)
        self.assertEqual(len(alerts_early), 0)
        mock_send.assert_not_called()

        # Class already started (16:05) -> too late
        too_late = datetime(2026, 11, 23, 16, 5, 0, tzinfo=tz)
        alerts_late = self.service.check_and_send_alerts(current_time=too_late)
        self.assertEqual(len(alerts_late), 0)
        mock_send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
