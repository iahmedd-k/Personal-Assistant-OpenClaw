import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

from app.services.habit_service import HabitService
from app.services.whatsapp_service import format_whatsapp_message
from app.services.alert_service import AlertService
from app.services.groq_service import GroqService
from app.services.memory_service import MemoryService


class HabitServiceTests(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())
        self.patcher = patch("app.services.habit_service.settings.DATA_DIR", self.test_dir)
        self.patcher.start()
        self.service = HabitService()

    def tearDown(self):
        self.patcher.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_add_and_list_habits(self):
        habit = self.service.add_habit("Morning Exercise", days="weekdays", reminder_time="7am")
        self.assertEqual(habit["id"], 1)
        self.assertEqual(habit["title"], "Morning Exercise")
        self.assertEqual(habit["reminder_time"], "07:00")
        self.assertEqual(len(habit["days"]), 5)
        self.assertIn("Monday", habit["days"])
        self.assertNotIn("Saturday", habit["days"])

        habits = self.service.list_habits()
        self.assertEqual(len(habits), 1)
        self.assertEqual(habits[0]["title"], "Morning Exercise")

    def test_add_habit_validation(self):
        with self.assertRaises(ValueError):
            self.service.add_habit("")
        with self.assertRaises(ValueError):
            self.service.add_habit("   ")
        with self.assertRaises(ValueError):
            self.service.add_habit("a" * 201)

    def test_parse_days(self):
        self.assertEqual(len(HabitService.parse_days("daily")), 7)
        self.assertEqual(len(HabitService.parse_days("everyday")), 7)
        self.assertEqual(len(HabitService.parse_days("weekdays at 8:00 AM")), 5)
        self.assertEqual(len(HabitService.parse_days("weekends")), 2)
        parsed = HabitService.parse_days("mon wed fri at 6pm")
        self.assertEqual(parsed, ["Monday", "Wednesday", "Friday"])

    def test_parse_reminder_time(self):
        self.assertEqual(HabitService.parse_reminder_time("7am"), "07:00")
        self.assertEqual(HabitService.parse_reminder_time("07:30 AM"), "07:30")
        self.assertEqual(HabitService.parse_reminder_time("6pm"), "18:00")
        self.assertEqual(HabitService.parse_reminder_time("18:45"), "18:45")
        self.assertIsNone(HabitService.parse_reminder_time("none"))
        self.assertIsNone(HabitService.parse_reminder_time("no reminder"))
        self.assertIsNone(HabitService.parse_reminder_time("skip"))

    def test_log_habit_and_streak(self):
        habit = self.service.add_habit("Reading Quran", days="daily")
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

        # Log yesterday then today
        self.service.log_habit(habit["id"], date_str=yesterday)
        logged = self.service.log_habit(habit["id"], date_str=today)
        self.assertEqual(logged["streak"], 2)

    def test_delete_habit(self):
        habit = self.service.add_habit("Gym", days="daily")
        self.assertTrue(self.service.delete_habit(habit["id"]))
        self.assertEqual(len(self.service.list_habits()), 0)
        self.assertFalse(self.service.delete_habit(999))

    def test_get_habits_for_day(self):
        self.service.add_habit("Weekday Work", days="weekdays")
        self.service.add_habit("Weekend Relax", days="weekends")

        monday_habits = self.service.get_habits_for_day(day_name="Monday")
        self.assertEqual(len(monday_habits), 1)
        self.assertEqual(monday_habits[0]["title"], "Weekday Work")
        self.assertFalse(monday_habits[0]["completed_today"])

        sunday_habits = self.service.get_habits_for_day(day_name="Sunday")
        self.assertEqual(len(sunday_habits), 1)
        self.assertEqual(sunday_habits[0]["title"], "Weekend Relax")


class HabitWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())
        self.patchers = [
            patch("app.services.habit_service.settings.DATA_DIR", self.test_dir),
            patch("app.services.memory_service.settings.DATA_DIR", self.test_dir),
            patch("app.services.expense_service.settings.DATA_DIR", self.test_dir),
            patch("app.services.alert_service.settings.DATA_DIR", self.test_dir),
        ]
        for p in self.patchers:
            p.start()
        self.habit_service = HabitService()
        self.memory_service = MemoryService()
        self.groq_service = GroqService.__new__(GroqService)
        self.groq_service.client = MagicMock()

    def tearDown(self):
        for p in self.patchers:
            p.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_interactive_habit_setup(self):
        with (
            patch("app.services.groq_service.memory_service", self.memory_service),
            patch("app.services.groq_service.habit_service", self.habit_service),
        ):
            # Step 1: User says "add habit gym" without schedule
            reply1 = self.groq_service._execute_intent_action("add habit gym", session_id="user1")
            self.assertIn("Habit Setup: gym", reply1)
            self.assertIn("Which days do you want to track this?", reply1)

            # Confirm pending action was set
            pending = self.memory_service.get_pending_action("user1")
            self.assertIsNotNone(pending)
            self.assertEqual(pending.get("type"), "set_habit_schedule")
            self.assertEqual(pending.get("habit_title"), "gym")

            # Step 2: User replies with schedule "Everyday at 7am"
            reply2 = self.groq_service._execute_intent_action("Everyday at 7am", session_id="user1")
            self.assertIn("Habit Created: gym", reply2)
            self.assertIn("07:00", reply2)

            # Confirm pending action was cleared
            self.assertIsNone(self.memory_service.get_pending_action("user1"))

            # Confirm habit exists in service
            habits = self.habit_service.list_habits()
            self.assertEqual(len(habits), 1)
            self.assertEqual(habits[0]["title"], "gym")
            self.assertEqual(habits[0]["reminder_time"], "07:00")

    def test_interactive_habit_cancel(self):
        with (
            patch("app.services.groq_service.memory_service", self.memory_service),
            patch("app.services.groq_service.habit_service", self.habit_service),
        ):
            self.groq_service._execute_intent_action("add habit meditation", session_id="user2")
            reply = self.groq_service._execute_intent_action("cancel", session_id="user2")
            self.assertIn("Cancelled habit setup for *meditation*", reply)
            self.assertIsNone(self.memory_service.get_pending_action("user2"))
            self.assertEqual(len(self.habit_service.list_habits()), 0)

    def test_habit_check_off(self):
        self.habit_service.add_habit("Gym", days="daily")
        with (
            patch("app.services.groq_service.memory_service", self.memory_service),
            patch("app.services.groq_service.habit_service", self.habit_service),
        ):
            reply = self.groq_service._execute_intent_action("gym done", session_id="user3")
            self.assertIn("Habit Completed: Gym", reply)
            self.assertIn("Current Streak: 1 days", reply)

    def test_habit_listing_and_deletion(self):
        self.habit_service.add_habit("Running", days="weekdays", reminder_time="6am")
        with (
            patch("app.services.groq_service.memory_service", self.memory_service),
            patch("app.services.groq_service.habit_service", self.habit_service),
        ):
            list_reply = self.groq_service._execute_intent_action("my habits", session_id="user4")
            self.assertIn("Habit Tracker Summary:", list_reply)
            self.assertIn("Running", list_reply)

            del_reply = self.groq_service._execute_intent_action("delete habit Running", session_id="user4")
            self.assertIn("Removed habit *Running*", del_reply)
            self.assertEqual(len(self.habit_service.list_habits()), 0)


class NoEmojiAndAlertTests(unittest.TestCase):
    def setUp(self):
        self.test_dir = Path(tempfile.mkdtemp())
        self.patchers = [
            patch("app.services.habit_service.settings.DATA_DIR", self.test_dir),
            patch("app.services.memory_service.settings.DATA_DIR", self.test_dir),
            patch("app.services.alert_service.settings.DATA_DIR", self.test_dir),
        ]
        for p in self.patchers:
            p.start()
        self.habit_service = HabitService()
        self.memory_service = MemoryService()
        self.alert_service = AlertService()

    def tearDown(self):
        for p in self.patchers:
            p.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_format_whatsapp_message_strips_all_emojis(self):
        raw = "🔔 *Class Alert*\n\n📚 *Subject:* COAL\n🏛 *Room:* 202\n• Item 1\n⏰ 12:00 PM\n🎉 Done!"
        cleaned = format_whatsapp_message(raw)
        self.assertNotIn("🔔", cleaned)
        self.assertNotIn("📚", cleaned)
        self.assertNotIn("🏛", cleaned)
        self.assertNotIn("⏰", cleaned)
        self.assertNotIn("🎉", cleaned)
        self.assertIn("*Class Alert*", cleaned)
        self.assertIn("• Item 1", cleaned)

    def test_alert_messages_have_no_emojis(self):
        class_info = {
            "subject": "COAL Theory",
            "room": "202",
            "instructor": "Muhammad Arshad",
            "time": "12:00 PM - 01:00 PM",
            "type": "Lecture"
        }
        alert = self.alert_service.format_alert_message(class_info, minutes_left=10)
        self.assertNotIn("🔔", alert)
        self.assertNotIn("📚", alert)
        self.assertIn("*Class Alert (Starts in 10 minutes)*", alert)

        morning = self.alert_service.format_morning_reminder()
        self.assertNotIn("🌅", morning)
        self.assertNotIn("📅", morning)
        self.assertNotIn("📌", morning)
        self.assertIn("*Good Morning Ahmed - Daily Brief (06:00 AM)*", morning)

        night = self.alert_service.format_night_reminder()
        self.assertNotIn("🌙", night)
        self.assertNotIn("🎯", night)
        self.assertIn("*Night Review & Tomorrow's Plan (10:00 PM)*", night)

    def test_morning_and_night_reminders_include_habits(self):
        with (
            patch("app.services.alert_service.habit_service", self.habit_service),
            patch("app.services.alert_service.memory_service", self.memory_service),
        ):
            self.habit_service.add_habit("Workout", days="daily", reminder_time="7am")
            morning = self.alert_service.format_morning_reminder()
            self.assertIn("*Today's Habits:*", morning)
            self.assertIn("Workout", morning)

            night = self.alert_service.format_night_reminder()
            self.assertIn("*Today's Habit Review:*", night)
            self.assertIn("Workout", night)


if __name__ == "__main__":
    unittest.main()
