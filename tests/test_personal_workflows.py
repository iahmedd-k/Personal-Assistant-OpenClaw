import asyncio
import json
import requests
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app.services.academic_service import AcademicService
from app.services.date_utils import parse_natural_date
from app.services.email_service import EmailService
from app.services.expense_service import ExpenseService
from app.services.groq_service import GroqService
from app.services.memory_service import MemoryService
from app.services.whatsapp_service import WhatsAppService, format_whatsapp_message
from fastapi import HTTPException


class PersonalWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.data_dir = Path(self.temp_dir.name)

    def make_expense_service(self):
        service = ExpenseService.__new__(ExpenseService)
        service.data_dir = self.data_dir
        service.expenses_file = self.data_dir / "expenses.json"
        service.config_file = self.data_dir / "expense_config.json"
        service.recurring_file = self.data_dir / "recurring_bills.json"
        service.wallet_file = self.data_dir / "wallet.json"
        service.loans_file = self.data_dir / "loans.json"
        service.due_payments_file = self.data_dir / "due_payments.json"
        service._init_storage()
        return service

    def make_memory_service(self):
        service = MemoryService.__new__(MemoryService)
        service.data_dir = self.data_dir
        service.notes_file = self.data_dir / "notes.json"
        service.tasks_file = self.data_dir / "tasks.json"
        service.goals_file = self.data_dir / "goals.json"
        service.history_file = self.data_dir / "chat_history.json"
        service.schedule_file = self.data_dir / "class_schedule.json"
        service.expense_config_file = self.data_dir / "expense_config.json"
        service.pending_actions_file = self.data_dir / "pending_actions.json"
        service._init_files()
        return service

    def make_academic_service(self):
        service = AcademicService.__new__(AcademicService)
        service.data_dir = self.data_dir
        service.assignments_file = self.data_dir / "assignments.json"
        service._init_files()
        return service

    def make_email_service(self):
        service = EmailService.__new__(EmailService)
        service.data_dir = self.data_dir
        service.emails_file = self.data_dir / "emails.json"
        service.config_file = self.data_dir / "email_config.json"
        service.cookies_file = self.data_dir / "gmail_cookies.json"
        service._init_files()
        return service

    def test_chat_history_is_neither_initialized_read_nor_written(self):
        history_file = self.data_dir / "chat_history.json"
        legacy_history = '[{"session_id":"old","role":"user","content":"keep this"}]'
        history_file.write_text(legacy_history, encoding="utf-8")
        memory = self.make_memory_service()

        self.assertEqual(memory.get_chat_history("old"), [])
        memory.save_chat_message("new", "user", "do not persist")

        self.assertEqual(history_file.read_text(encoding="utf-8"), legacy_history)

    def test_chat_saves_classified_standalone_statement_as_timestamped_note(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        statement = "  I prefer quiet study rooms in the morning.  \n"
        self.set_ai_intent(assistant, "capture_note")
        legacy_history_file = memory.history_file
        legacy_history = '[{"session_id":"old","role":"user","content":"leave untouched"}]'
        legacy_history_file.write_text(legacy_history, encoding="utf-8")

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            response = assistant.chat(statement, session_id="owner")

        notes = memory.list_notes()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["content"], statement)
        self.assertEqual(notes[0]["title"], "I prefer quiet study rooms in the morning.")
        self.assertEqual(notes[0]["category"], "auto_capture")
        datetime.fromisoformat(notes[0]["created_at"])
        self.assertIn(notes[0]["created_at"], response["response"])
        messages = assistant.client.chat.completions.create.call_args.kwargs["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[1], {"role": "user", "content": statement})
        self.assertNotIn("leave untouched", str(messages))
        self.assertEqual(memory.get_chat_history("owner"), [])
        self.assertEqual(legacy_history_file.read_text(encoding="utf-8"), legacy_history)

    def test_ordinary_answer_does_not_create_an_automatic_note(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        self.set_ai_intent(assistant, "answer", {"reply": "Hello!"})

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            assistant.chat("Hey, how are you?", session_id="owner")

        self.assertEqual(memory.list_notes(), [])

    @staticmethod
    def set_ai_intent(assistant, intent, fields=None):
        tool_call = MagicMock()
        tool_call.function.name = "interpret_request"
        tool_call.function.arguments = json.dumps({"intent": intent, **(fields or {})})
        message = MagicMock()
        message.tool_calls = [tool_call]
        completion = MagicMock()
        completion.choices = [MagicMock(message=message)]
        assistant.client.chat.completions.create.return_value = completion

    def test_deleting_expense_restores_wallet_balance(self):
        service = self.make_expense_service()
        transaction = service.add_transaction(125, description="Lunch")

        self.assertEqual(service.get_wallet_balance(), -125)
        self.assertTrue(service.delete_transaction(transaction["id"]))
        self.assertEqual(service.get_wallet_balance(), 0)

    def test_expense_amount_must_be_positive_and_finite(self):
        service = self.make_expense_service()

        for amount in (0, -10, float("nan"), float("inf")):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    service.add_transaction(amount, description="Invalid")

        self.assertEqual(service.get_wallet_balance(), 0)
        self.assertEqual(service.get_transactions(), [])

    def test_expense_config_saves_monthly_budget(self):
        service = self.make_expense_service()
        service.update_config(monthly_budget=30000)

        self.assertEqual(service.get_summary()["monthly_budget"], 30000)

    def test_google_sheet_sync_rejects_application_errors_even_with_http_200(self):
        service = self.make_expense_service()
        response = MagicMock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {"status": "error", "error": "Invalid record"}

        with patch("app.services.expense_service.requests.post", return_value=response):
            synced = service._send_to_google_sheet(
                {
                    "id": 7,
                    "date": "2026-11-22",
                    "category": "Food",
                    "description": "Lunch",
                    "amount": 100,
                    "type": "Expense",
                    "balance": -100,
                },
                "https://example.test/webhook",
            )

        self.assertFalse(synced)

    def test_google_sheet_full_sync_upserts_all_financial_record_types(self):
        service = self.make_expense_service()
        service.add_transaction(500, category="Income", description="Cash added", type="Income")
        service.add_loan(
            "Muhammad Noman",
            3000,
            loan_type="borrowed",
            due_date="2026-11-28",
            record_transaction=False,
        )
        service.add_due_payment("Hostel Rent", 1000, "2026-11-30")
        service.add_recurring_bill("Internet", 2000, due_day=10)
        service.update_config(google_sheet_webhook="https://example.test/webhook")
        posted_payloads = []

        def successful_post(_url, json, **_kwargs):
            posted_payloads.append(json)
            records = json["records"]
            response = MagicMock()
            response.ok = True
            response.status_code = 200
            response.json.return_value = {
                "status": "success",
                "target_tab": "Finnaces",
                "results": [
                    {"record_id": item["record_id"], "row_number": index + 2, "operation": "inserted"}
                    for index, item in enumerate(records)
                ],
            }
            return response

        with patch("app.services.expense_service.requests.post", side_effect=successful_post):
            result = service.sync_all_financial_data()

        self.assertEqual(result["synced_records"], 5)
        self.assertEqual(
            result["record_counts"],
            {
                "transaction": 1,
                "loan": 1,
                "due_payment": 1,
                "recurring_bill": 1,
                "wallet": 1,
            },
        )
        self.assertEqual(posted_payloads[0]["action"], "upsert_batch")
        records_by_id = {
            item["record_id"]: item for item in posted_payloads[0]["records"]
        }
        self.assertEqual(
            set(records_by_id),
            {
                "transaction:1",
                "loan:1",
                "due_payment:1",
                "recurring_bill:1",
                "wallet:current",
            },
        )
        self.assertIn("ledger loan #1", records_by_id["loan:1"]["description"])
        self.assertEqual(records_by_id["due_payment:1"]["type"], "Upcoming Payment")
        self.assertIn("ledger payment #1", records_by_id["due_payment:1"]["description"])
        self.assertTrue(service.get_transactions()[0]["synced_to_sheet"])

    def test_corrupt_expense_json_is_reported_instead_of_treated_as_empty(self):
        service = self.make_expense_service()
        service.expenses_file.write_text("{", encoding="utf-8")

        with self.assertRaises(ValueError):
            service.get_transactions()

    def test_repayment_for_unknown_person_does_not_change_any_loan(self):
        service = self.make_expense_service()
        service.add_loan("Ali", 100)
        service.add_loan("Zara", 80)
        before_balance = service.get_wallet_balance()

        result = service.repay_loan("Someone Else", 25)

        self.assertIsNone(result)
        self.assertEqual(
            [(loan["person"], loan["amount_left"]) for loan in service.list_active_loans()],
            [("Ali", 100), ("Zara", 80)],
        )
        self.assertEqual(service.get_wallet_balance(), before_balance)

    def test_deleting_linked_loan_transaction_reverts_loan_and_wallet(self):
        service = self.make_expense_service()
        loan = service.add_loan("Ali", 200)
        transaction = service.get_transactions(limit=1)[0]

        self.assertTrue(service.delete_transaction(transaction["id"]))
        self.assertEqual(service.get_wallet_balance(), 0)
        self.assertEqual(service.get_loans(), [])

    def test_deleting_loan_repayment_restores_outstanding_amount(self):
        service = self.make_expense_service()
        loan = service.add_loan("Ali", 200)
        repayment = service.repay_loan("Ali", 75)
        transaction = service.get_transactions(limit=1)[0]

        self.assertEqual(repayment["amount_left"], 125)
        self.assertTrue(service.delete_transaction(transaction["id"]))
        restored_loan = service.get_loans()[0]
        self.assertEqual(restored_loan["id"], loan["id"])
        self.assertEqual(restored_loan["amount_left"], 200)
        self.assertEqual(service.get_wallet_balance(), 200)

    def test_common_expense_phrases_and_comma_amounts_are_parsed(self):
        service = self.make_expense_service()

        short_form = service.parse_natural_expense("spent 350 biryani")
        grouped_amount = service.parse_natural_expense("I spent Rs. 1,200 on Lunch")

        self.assertEqual(short_form["amount"], 350)
        self.assertEqual(short_form["description"].casefold(), "biryani")
        self.assertEqual(grouped_amount["amount"], 1200)
        self.assertEqual(grouped_amount["description"].casefold(), "lunch")
        self.assertEqual(service.get_wallet_balance(), -1550)

    def test_daily_summary_excludes_transactions_from_other_days(self):
        service = self.make_expense_service()
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        service.add_transaction(150, description="Lunch", date=f"{today} 12:00")
        service.add_transaction(300, description="Dinner", date=f"{yesterday} 19:00")

        summary = service.get_daily_summary(today)

        self.assertEqual(summary["total_expense"], 150)
        self.assertEqual([item["description"] for item in summary["expenses"]], ["Lunch"])

    def test_recurring_bill_dates_use_real_month_lengths(self):
        service = self.make_expense_service()
        bill = service.add_recurring_bill("Rent", 12000, due_day=1)

        class JanuaryEnd(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 31)

        with patch("app.services.expense_service.datetime", JanuaryEnd):
            upcoming = service.get_upcoming_deadlines()

        self.assertEqual(bill["due_day"], 1)
        self.assertEqual(upcoming[0]["due_date"], "2026-02-01")
        self.assertEqual(upcoming[0]["days_left"], 1)

    def test_paid_to_named_lender_is_recorded_as_repayment(self):
        service = self.make_expense_service()
        service.add_loan("Ali", 200)

        result = service.parse_natural_expense("paid 75 to Ali")

        self.assertEqual(result["type"], "LoanRepaid")
        self.assertEqual(result["person"], "Ali")
        self.assertEqual(result["amount_left"], 125)
        self.assertEqual(service.get_wallet_balance(), 125)

    def test_paid_to_person_who_owes_me_does_not_mark_their_repayment(self):
        service = self.make_expense_service()
        service.add_loan("Ali", 100, loan_type="lent")
        before_balance = service.get_wallet_balance()

        result = service.parse_natural_expense("paid 25 to Ali")

        self.assertIsNone(result)
        self.assertEqual(service.get_wallet_balance(), before_balance)
        self.assertEqual(service.list_active_loans()[0]["amount_left"], 100)

    def test_received_repayment_is_applied_to_the_lent_loan(self):
        service = self.make_expense_service()
        service.add_loan("Ali", 100, loan_type="lent")

        result = service.parse_natural_expense("received 25 from Ali")

        self.assertEqual(result["type"], "LoanRepaid")
        self.assertEqual(result["amount_left"], 75)
        self.assertEqual(service.get_wallet_balance(), -75)

    def test_task_with_deadline_but_no_title_gets_a_prompt(self):
        memory = self.make_memory_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"

        with patch("app.services.groq_service.memory_service", memory):
            response = assistant._execute_intent_action(
                "task: by tomorrow", session_id="test"
            )

        self.assertIn("include a task name", response)
        self.assertEqual(memory.list_tasks(include_completed=True), [])

    def test_task_creation_rejects_empty_titles_and_unknown_priorities(self):
        service = self.make_memory_service()

        with self.assertRaises(ValueError):
            service.add_task("   ")
        with self.assertRaises(ValueError):
            service.add_task("Call doctor", priority="urgent-ish")

        self.assertEqual(service.list_tasks(include_completed=True), [])

    def test_task_deadline_followup_is_limited_to_the_asking_session(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            assistant._execute_intent_action(
                "task: submit the assignment", session_id="whatsapp-owner"
            )

            other_session = assistant._execute_intent_action(
                "Friday 5 PM", session_id="web-session"
            )
            task_before_followup = memory.list_tasks()[0]
            owner_session = assistant._execute_intent_action(
                "Friday 5 PM", session_id="whatsapp-owner"
            )

        self.assertIsNone(other_session)
        self.assertIsNone(task_before_followup["due_date"])
        self.assertIn("Friday 5 PM", owner_session)
        self.assertEqual(memory.list_tasks()[0]["due_date"], "Friday 5 PM")

    def test_loan_due_date_followup_is_limited_to_the_asking_session(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        loan = expense.add_loan("Ali", 2000, loan_type="borrowed")
        memory.set_pending_action(
            "whatsapp-owner",
            {
                "type": "set_loan_due_date",
                "loan_id": loan["id"],
                "person": loan["person"],
            },
        )
        assistant = GroqService.__new__(GroqService)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            other_session = assistant._execute_intent_action(
                "tomorrow", session_id="web-session"
            )
            owner_session = assistant._execute_intent_action(
                "tomorrow", session_id="whatsapp-owner"
            )

        self.assertIsNone(other_session)
        self.assertIn("Due Date Set for Loan", owner_session)
        self.assertIsNotNone(expense.get_loans()[0]["due_date"])

    def test_expense_question_during_deadline_followup_is_not_saved_as_deadline(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        today = datetime.now().strftime("%Y-%m-%d")
        expense.add_transaction(275, description="Lunch", date=f"{today} 12:00")

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            assistant._execute_intent_action(
                "task: go to university", session_id="whatsapp-owner"
            )
            response = assistant._execute_intent_action(
                "can you telle me today expanses", session_id="whatsapp-owner"
            )

        self.assertIn("275", response)
        self.assertIn("Lunch", response)
        self.assertIsNone(memory.list_tasks()[0]["due_date"])

    def test_completed_task_cannot_be_completed_again(self):
        service = self.make_memory_service()
        task = service.add_task("Submit assignment")

        self.assertTrue(service.complete_task(task["id"]))
        self.assertFalse(service.complete_task(task["id"]))

    def test_expense_clear_preserves_income_loan_history_and_wallet(self):
        service = self.make_expense_service()
        service.set_wallet_balance(500)
        service.add_loan("Ali", 200)
        service.add_transaction(75, description="Lunch", type="Expense")
        service.add_transaction(50, description="Allowance", type="Income")
        wallet_before = service.get_wallet_balance()

        removed = service.clear_all_expenses()

        self.assertEqual(removed, 1)
        self.assertEqual(service.get_wallet_balance(), wallet_before)
        self.assertEqual(service.get_summary()["total_expense"], 0)
        self.assertEqual(service.get_summary()["total_income"], 250)
        self.assertEqual(service.list_active_loans()[0]["amount_left"], 200)
        self.assertEqual(
            {item["category"] for item in service.get_transactions()},
            {"Loans & Udhaar", "Income / Allowance"},
        )

    def test_clear_expenses_requires_session_scoped_confirmation(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        expense.add_transaction(100, description="Lunch")

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            prompt = assistant._execute_intent_action(
                "clear all the existing expenses", session_id="owner"
            )
            self.assertIn("Reply yes", prompt)
            self.assertEqual(len(expense.get_transactions()), 1)

            other_session = assistant._execute_intent_action("yes", session_id="other")
            self.assertIn("haven't changed anything", other_session)
            self.assertEqual(len(expense.get_transactions()), 1)

            result = assistant._execute_intent_action("yes", session_id="owner")

        self.assertIn("Cleared 1 local expense-history entry", result)
        self.assertEqual(expense.get_transactions(), [])

    def test_chat_financial_updates_do_not_fall_through_to_model(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        loan = expense.add_loan("Ali", 2000)
        balance_before = expense.get_wallet_balance()

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            response = assistant._execute_intent_action(
                "change the current cash to 500 and loan to 3000. update the values",
                session_id="owner",
            )

        self.assertIn("haven't changed either value", response)
        self.assertEqual(expense.get_wallet_balance(), balance_before)
        self.assertEqual(expense.get_loans()[0]["amount"], loan["amount"])

    def test_chat_ai_interprets_existing_loan_without_treating_date_as_amount(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        self.set_ai_intent(
            assistant,
            "record_existing_loan",
            {
                "person": "Muhammad Noman",
                "amount": 3000,
                "loan_direction": "borrowed",
                "due_date": "2026-11-28",
            },
        )
        expense.set_wallet_balance(500)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
            patch.object(assistant, "_build_system_prompt", return_value="Current saved context."),
        ):
            result = assistant.chat(
                "add a loan due 28 Nov total 3000 i have to pay . Muhammad Noman",
                session_id="owner",
                source="whatsapp",
            )

        self.assertIn("Rs. 3,000", result["response"])
        self.assertIn("2026-11-28", result["response"])
        self.assertEqual(expense.get_loans()[0]["person"], "Muhammad Noman")
        self.assertEqual(expense.get_loans()[0]["amount"], 3000)
        self.assertEqual(expense.get_wallet_balance(), 500)
        self.assertEqual(expense.get_transactions(), [])
        assistant.client.chat.completions.create.assert_called_once()

    def test_chat_ai_interprets_due_payment_and_deduplicates_rephrasing(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        self.set_ai_intent(
            assistant,
            "add_due_payment",
            {"title": "Hostel Rent", "amount": 1000, "due_date": "2026-11-30"},
        )
        assistant.client.chat.completions.create.side_effect = [
            assistant.client.chat.completions.create.return_value,
            assistant.client.chat.completions.create.return_value,
        ]

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
            patch.object(assistant, "_build_system_prompt", return_value="Current saved context."),
        ):
            first = assistant.chat(
                "also 1k due to hostel Rent pay before 30 November",
                session_id="owner",
                source="whatsapp",
            )
            duplicate = assistant.chat(
                "also 1000 dues i have to pay to hostel rent due 30 nov",
                session_id="owner",
                source="whatsapp",
            )

        self.assertIn("Rs. 1,000", first["response"])
        self.assertIn("already recorded", duplicate["response"])
        self.assertEqual(len(expense.list_due_payments(include_paid=True)), 1)
        self.assertEqual(expense.list_due_payments(include_paid=True)[0]["due_date"], "2026-11-30")
        self.assertEqual(expense.get_wallet_balance(), 0)
        self.assertEqual(assistant.client.chat.completions.create.call_count, 2)

    def test_chat_ai_routes_task_list_queries_to_saved_records(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        self.set_ai_intent(assistant, "task_list")

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
            patch.object(assistant, "_build_system_prompt", return_value="Current saved context."),
        ):
            result = assistant.chat(
                "any tasks in todos",
                session_id="owner",
                source="whatsapp",
            )

        self.assertIn("no active tasks", result["response"].casefold())
        self.assertEqual(assistant.client.chat.completions.create.call_count, 1)

    def test_total_expenses_phrase_uses_saved_ledger(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        expense.add_transaction(225, description="Petrol")

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            response = assistant._execute_intent_action(
                "total expenses till now", session_id="owner"
            )

        self.assertIn("Recorded expenses (all time): 225", response)

    def test_recurring_due_date_update_does_not_create_new_bill(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        bill = expense.add_recurring_bill("Hostel Rent", 8000, due_day=1)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            response = assistant._execute_intent_action(
                "change the regular rent due date default which is recurring to 10 December",
                session_id="owner",
            )

        self.assertIn("10th", response)
        self.assertEqual(len(expense.get_recurring_bills()), 1)
        self.assertEqual(expense.get_recurring_bills()[0]["id"], bill["id"])
        self.assertEqual(expense.get_recurring_bills()[0]["amount"], 8000)
        self.assertEqual(expense.get_recurring_bills()[0]["due_day"], 10)

    def test_ambiguous_recurring_due_update_does_not_fall_through_to_model(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        expense.add_recurring_bill("Hostel Rent", 8000, due_day=1)
        expense.add_recurring_bill("Internet Package", 2500, due_day=10)
        assistant = GroqService.__new__(GroqService)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            response = assistant._execute_intent_action(
                "change the recurring due date to 10", session_id="owner"
            )

        self.assertIn("haven't changed a bill", response)
        self.assertEqual(
            [bill["due_day"] for bill in expense.get_recurring_bills()],
            [1, 10],
        )

    def test_one_off_payment_k_amount_is_not_saved_as_recurring(self):
        service = self.make_expense_service()

        result = service.parse_natural_expense(
            "add 1k hostel rent due payment which i have to pay before 29 November 2026"
        )

        self.assertEqual(result["type"], "DuePayment")
        self.assertEqual(result["title"], "hostel rent")
        self.assertEqual(result["amount"], 1000)
        self.assertEqual(result["due_date"], "2026-11-29")
        self.assertEqual(service.get_recurring_bills(), [])
        self.assertEqual(service.list_due_payments()[0]["amount"], 1000)

    def test_natural_date_rejects_past_dates_and_resolves_next_weekday(self):
        today = date(2026, 11, 22)

        self.assertEqual(
            parse_natural_date("next Sunday", today),
            date(2026, 11, 29),
        )
        self.assertEqual(
            parse_natural_date("yesterday", today),
            date(2026, 11, 21),
        )
        with self.assertRaisesRegex(ValueError, "already passed"):
            parse_natural_date("28 September", today)

    def test_multiple_yesterday_expenses_are_saved_individually_on_correct_date(self):
        service = self.make_expense_service()
        service.set_wallet_balance(500)
        today = datetime.now().date()
        expected_date = (today - timedelta(days=1)).isoformat()

        result = service.parse_natural_expenses(
            "yesterday expases. 70 butter, 50 tea, 50 fruit, 120 breakfast"
        )

        self.assertEqual(result["type"], "Expenses")
        self.assertEqual(result["total"], 290)
        self.assertEqual(result["wallet_balance"], 210)
        self.assertEqual(
            [(item["amount"], item["description"]) for item in result["entries"]],
            [(70, "butter"), (50, "tea"), (50, "fruit"), (120, "breakfast")],
        )
        self.assertTrue(all(
            item["date"].startswith(expected_date)
            for item in service.get_transactions(limit=10)
        ))

    def test_yesterday_expense_summary_is_local_and_does_not_infer_transactions(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        target = (datetime.now().date() - timedelta(days=1)).isoformat()
        expense.add_transaction(25, description="Tea", date=target)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            response = assistant._execute_intent_action(
                "yesterday expanses", session_id="owner"
            )

        self.assertIn("Yesterday's expenses", response)
        self.assertIn("25", response)

    def test_financial_typo_query_uses_records_not_llm_fallback(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        expense.add_loan("Noman", 3000)
        expense.set_wallet_balance(700)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            response = assistant._execute_intent_action(
                "curret finnaceial inforamtion", session_id="owner"
            )

        self.assertIn("Wallet cash: 700", response)
        self.assertIn("Noman", response)
        self.assertNotIn("Ali", response)

    def test_removing_orphaned_dummy_loan_transaction_preserves_wallet(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        expense.set_wallet_balance(1200)
        expense.add_transaction(
            2000,
            category="Loans & Udhaar",
            description="Borrowed from Ali",
            type="Income",
            update_wallet=False,
        )

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            response = assistant._execute_intent_action(
                "remove the ali loan permanently it is dummy data",
                session_id="owner",
            )

        self.assertIn("Removed Ali's dummy loan", response)
        self.assertEqual(expense.get_wallet_balance(), 1200)
        self.assertEqual(expense.list_active_loans(), [])
        self.assertEqual(expense.get_transactions(), [])

    def test_natural_task_add_and_assignment_completion_update_storage(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        assignment = academic.add_assignment(
            title="CS455 CNN Architecture assignment",
            course="CS455",
            due_date="2026-11-28",
        )

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            add_response = assistant._execute_intent_action(
                "add this new taks; work on pdc project", session_id="owner"
            )
            complete_response = assistant._execute_intent_action(
                "mark the CNN Architecture assignment as done", session_id="owner"
            )

        self.assertIn("work on pdc project", add_response.casefold())
        self.assertEqual(memory.list_tasks()[0]["title"], "work on pdc project")
        self.assertIn("assignment", complete_response)
        self.assertEqual(academic.list_assignments()[0]["status"], "submitted")
        self.assertEqual(academic.list_assignments()[0]["id"], assignment["id"])

    def test_add_new_task_accepts_trailing_period_before_title(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            result = assistant._execute_intent_action(
                "add new task . read quran", session_id="owner"
            )

        self.assertIn("Task Registered", result)
        self.assertIn("read quran", result)
        self.assertNotIn("Google Sheets", result)
        self.assertEqual([task["title"] for task in memory.list_tasks()], ["read quran"])

    def test_task_completion_reply_omits_sheet_sync_status(self):
        memory = self.make_memory_service()
        task = memory.add_task("Read Quran")
        assistant = GroqService.__new__(GroqService)

        with patch("app.services.groq_service.memory_service", memory):
            result = assistant._execute_intent_action(
                f"complete task #{task['id']}", session_id="owner"
            )

        self.assertIn("Completed", result)
        self.assertNotIn("Google Sheets", result)
        self.assertTrue(memory.list_tasks(include_completed=True)[0]["completed"])

    def test_chat_routes_task_typos_before_ai_classifier(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        assistant.client = MagicMock()

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
            patch.object(assistant, "_interpret_message", side_effect=AssertionError("AI classifier should be bypassed")),
        ):
            result = assistant.chat(
                "dd new task . read quran",
                session_id="owner",
                source="whatsapp",
            )

        self.assertEqual(result["model"], "local-task-record")
        self.assertIn("read quran", result["response"])
        self.assertEqual([task["title"] for task in memory.list_tasks()], ["read quran"])

    def test_compound_task_remove_and_assignment_completion_confirm_as_one_action(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        assistant = GroqService.__new__(GroqService)
        task = memory.add_task("Complete Data Mining Lab 6")
        assignment = academic.add_assignment(
            "CNN Architecture assignment",
            course="CS455",
            due_date="2026-11-28",
        )

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            prompt = assistant._execute_intent_action(
                "remove the Complete Data Mining Lab 6 and update the status of "
                "CNN Architecture assignment to done",
                session_id="owner",
            )
            self.assertIn("Confirm both changes", prompt)
            self.assertEqual(memory.list_tasks()[0]["id"], task["id"])
            self.assertEqual(academic.list_assignments()[0]["status"], "pending")
            result = assistant._execute_intent_action("yes", session_id="owner")

        self.assertIn("Removed task", result)
        self.assertIn("Completed assignment", result)
        self.assertEqual(memory.list_tasks(), [])
        self.assertEqual(academic.list_assignments()[0]["id"], assignment["id"])
        self.assertEqual(academic.list_assignments()[0]["status"], "submitted")

    def test_goal_is_not_duplicated_into_task_ledger(self):
        memory = self.make_memory_service()

        memory.add_goal("Save for a laptop")

        self.assertEqual(len(memory.list_goals()), 1)
        self.assertEqual(memory.list_tasks(include_completed=True), [])

    def test_assignment_store_reports_corruption_instead_of_appearing_empty(self):
        service = self.make_academic_service()
        service.assignments_file.write_text("{", encoding="utf-8")

        with self.assertRaises(ValueError):
            service.list_assignments()

    def test_new_assignment_without_due_date_is_not_falsely_due_today(self):
        service = self.make_academic_service()

        assignment = service.add_assignment("Read chapter 1")

        self.assertIsNone(assignment["due_date"])

    def test_email_search_reports_recent_scope_and_matches_available_subject(self):
        service = self.make_email_service()
        service._write_emails([
            {
                "id": "1",
                "sender_name": "University",
                "subject": "Fee defaulter notice",
                "snippet": "Please review your account.",
                "unread": True,
            },
            {
                "id": "2",
                "sender_name": "Postman",
                "subject": "Product update",
                "snippet": "Your API collection.",
                "unread": False,
            },
        ])

        result = service.search_recent_emails("fee defaulter")

        self.assertEqual([item["id"] for item in result["results"]], ["1"])
        self.assertFalse(result["full_mailbox_searched"])
        self.assertIn("recent", result["scope"])

    def test_email_context_summary_uses_cache_without_live_mailbox_access(self):
        service = self.make_email_service()
        service._write_emails([
            {
                "id": "cached-1",
                "sender_name": "Professor",
                "subject": "Lab schedule",
                "unread": True,
            }
        ])

        with patch.object(service, "get_emails", side_effect=AssertionError("unexpected live fetch")):
            summary = service.format_email_summary()

        self.assertIn("Lab schedule", summary)

    def test_latest_email_detail_uses_cached_snippet_without_asking_for_email_name(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        email._write_emails([
            {
                "id": "latest-1",
                "sender_name": "Mohabbat Ali",
                "subject": "New assignment: Lab Project",
                "snippet": "Deep Learning Lab assignment Lab Project due Dec 5.",
                "date": "Nov 21",
                "unread": True,
            }
        ])
        assistant = GroqService.__new__(GroqService)

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
        ):
            result = assistant._execute_intent_action(
                "what is in the email", session_id="owner"
            )

        self.assertIn("Mohabbat Ali", result)
        self.assertIn("Lab Project", result)
        self.assertIn("due Dec 5", result)

    def test_chat_routes_latest_email_detail_before_ai_classifier(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()
        email._write_emails([
            {
                "id": "latest-1",
                "sender_name": "Mohabbat Ali",
                "subject": "New assignment: Lab Project",
                "snippet": "Deep Learning Lab assignment due Dec 5.",
                "date": "Nov 21",
                "unread": True,
            }
        ])
        assistant = GroqService.__new__(GroqService)
        assistant.client = MagicMock()

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
            patch.object(assistant, "_interpret_message", side_effect=AssertionError("AI classifier should be bypassed")),
        ):
            result = assistant.chat(
                "what is in the email",
                session_id="owner",
                source="whatsapp",
            )

        self.assertEqual(result["model"], "local-email-record")
        self.assertIn("Mohabbat Ali", result["response"])
        self.assertIn("due Dec 5", result["response"])

    def test_imap_unread_status_comes_from_seen_flag(self):
        service = self.make_email_service()
        read_email = b"Subject: Read message\r\nFrom: School <school@example.com>\r\n\r\nRead"
        unread_email = b"Subject: Unread message\r\nFrom: School <school@example.com>\r\n\r\nUnread"
        client = MagicMock()
        client.search.return_value = ("OK", [b"1 2"])
        client.fetch.side_effect = [
            ("OK", [(b"2 (FLAGS () RFC822 {10})", unread_email)]),
            ("OK", [(b"1 (FLAGS (\\Seen) RFC822 {10})", read_email)]),
        ]

        with patch("app.services.email_service.imaplib.IMAP4_SSL", return_value=client):
            emails = service._fetch_live_imap(
                {"host": "imap.example", "port": 993, "username": "u", "password": "p"},
                limit=2,
            )

        unread_by_subject = {item["subject"]: item["unread"] for item in emails}
        self.assertFalse(unread_by_subject["Read message"])
        self.assertTrue(unread_by_subject["Unread message"])
        self.assertEqual(client.fetch.call_args.args[1], "(FLAGS BODY.PEEK[])")

    def test_unsupported_financial_mutation_never_uses_model_as_success_fallback(self):
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        self.set_ai_intent(
            assistant,
            "legacy_command",
            {"command": "pay rent 1000"},
        )
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        academic = self.make_academic_service()
        email = self.make_email_service()

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch("app.services.groq_service.academic_service", academic),
            patch("app.services.groq_service.email_service", email),
            patch.object(assistant, "_build_system_prompt", return_value="Current saved context."),
        ):
            result = assistant.chat(
                "pay rent 1000",
                session_id="owner",
                source="whatsapp",
            )

        self.assertIn("haven't changed any records", result["response"])
        assistant.client.chat.completions.create.assert_called_once()

    def test_whatsapp_output_uses_supported_formatting(self):
        formatted = format_whatsapp_message(
            "## Wallet\n**Balance:** *Rs. 500*\n- Lunch\n[Open sheet](https://example.com)"
        )

        self.assertEqual(
            formatted,
            "*Wallet*\n*Balance:* *Rs. 500*\n• Lunch\nOpen sheet (https://example.com)",
        )

    def test_whatsapp_tables_are_readable_without_markdown_pipes(self):
        formatted = format_whatsapp_message(
            "| Task | Due |\n|---|---|\n| Rent | Friday |"
        )

        self.assertEqual(formatted, "Task • Due\nRent • Friday")

    def test_duplicate_whatsapp_webhook_does_not_repeat_actions(self):
        ai_result = {"response": "**Task saved**", "model": "test-model"}

        with patch("app.services.whatsapp_service.settings.DATA_DIR", self.data_dir):
            service = WhatsAppService()
            with patch("app.services.whatsapp_service.groq_service.chat", return_value=ai_result) as chat:
                first = asyncio.run(
                    service.handle_incoming_message("owner", "task: pay rent", "message-1")
                )
                restarted_service = WhatsAppService()
                duplicate = asyncio.run(
                    restarted_service.handle_incoming_message("owner", "task: pay rent", "message-1")
                )

        self.assertEqual(chat.call_count, 1)
        self.assertEqual(first["response"], "*Task saved*")
        self.assertEqual(duplicate["response"], "*Task saved*")
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(len(restarted_service.messages), 0)

    def test_meta_webhook_processes_all_text_and_interactive_replies(self):
        from app.routers.whatsapp import receive_webhook

        class FakeRequest:
            async def json(self):
                return {
                    "entry": [{
                        "changes": [{
                            "value": {
                                "messages": [
                                    {
                                        "from": "owner",
                                        "id": "message-1",
                                        "text": {"body": "show tasks"},
                                    },
                                    {
                                        "from": "owner",
                                        "id": "message-2",
                                        "interactive": {
                                            "button_reply": {
                                                "id": "complete_task_1",
                                                "title": "Complete task 1",
                                            }
                                        },
                                    },
                                ]
                            }
                        }]
                    }]
                }

        class FakeWhatsApp:
            def __init__(self):
                self.messages = []

            async def handle_incoming_message(self, sender, text, message_id=None):
                self.messages.append((sender, text, message_id))
                return {"response": "ok"}

        fake_whatsapp = FakeWhatsApp()
        with patch("app.routers.whatsapp.whatsapp_service", fake_whatsapp):
            result = asyncio.run(receive_webhook(FakeRequest()))

        self.assertEqual(result["status"], "processed")
        self.assertEqual(len(fake_whatsapp.messages), 2)
        self.assertEqual(fake_whatsapp.messages[1][1], "Complete task 1")
        self.assertEqual(fake_whatsapp.messages[1][2], "message-2")

    def test_whatsapp_send_is_restricted_to_explicit_owner_allowlist(self):
        from app.routers.whatsapp import SendMessageRequest, send_message

        fake_service = type(
            "FakeWhatsAppService",
            (),
            {
                "send_message": lambda self, recipient, message: {
                    "message_id": "test-message-id"
                }
            },
        )()
        with patch("app.routers.whatsapp.whatsapp_service", fake_service):
            result = asyncio.run(
                send_message(
                    SendMessageRequest(recipient="+92319946306", message="test")
                )
            )

        self.assertTrue(result["success"])
        self.assertEqual(result["message_id"], "test-message-id")

    def test_whatsapp_service_rejects_non_allowlisted_recipient(self):
        from app.services.whatsapp_service import WhatsAppService

        service = WhatsAppService.__new__(WhatsAppService)
        with patch.dict("os.environ", {"WHATSAPP_OWNER_ALLOWLIST": "92319946306"}):
            with self.assertRaises(PermissionError):
                service.send_message("+92300000000", "test")

    def test_whatsapp_service_sends_only_allowlisted_number_via_loopback_bridge(self):
        from app.services.whatsapp_service import WhatsAppService

        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"success": True, "message_id": "msg-1"}
        service = WhatsAppService.__new__(WhatsAppService)
        with (
            patch.dict("os.environ", {"WHATSAPP_OWNER_ALLOWLIST": "92319946306"}),
            patch("app.services.whatsapp_service.requests.post", return_value=response) as post,
        ):
            result = service.send_message("+92319946306", "test")

        self.assertEqual(result["message_id"], "msg-1")
        self.assertEqual(post.call_args.args[0], "http://127.0.0.1:8081/send")
        self.assertEqual(post.call_args.kwargs["json"]["recipient"], "92319946306")

    def test_whatsapp_status_does_not_trust_stale_connected_state(self):
        from app.services.whatsapp_service import WhatsAppService

        service = WhatsAppService.__new__(WhatsAppService)
        service.status = "connected"
        service.phone_number = "15555550124"
        service.connected_number = "+15555550123"
        service.qr_code_raw = None
        service.qr_code_image_base64 = None
        service.last_qr_time = None
        service.messages = []
        (self.data_dir / "whatsapp_state.json").write_text(
            json.dumps({
                "status": "connected",
                "connected_number": "+15555550123",
                "last_qr_time": None,
            }),
            encoding="utf-8",
        )
        with (
            patch("app.services.whatsapp_service.settings.DATA_DIR", self.data_dir),
            patch(
                "app.services.whatsapp_service.requests.get",
                side_effect=requests.ConnectionError("bridge is unavailable"),
            ),
        ):
            status = service.get_status()

        self.assertEqual(status["status"], "disconnected")
        self.assertIsNone(status["connected_number"])

    def test_whatsapp_bridge_monitor_restarts_exited_process(self):
        from app.services.whatsapp_service import WhatsAppService

        service = WhatsAppService.__new__(WhatsAppService)
        process = MagicMock()
        process.poll.return_value = 1
        service._bridge_proc = process
        service.start_baileys_bridge = MagicMock(return_value={"status": "connecting"})
        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])

        with patch("app.services.whatsapp_service.asyncio.sleep", sleep):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(service.monitor_baileys_bridge(interval_seconds=1))

        service.start_baileys_bridge.assert_called_once_with()

    def test_pairing_qr_route_returns_an_uncached_png(self):
        from app.routers.whatsapp import get_pairing_qr

        fake_service = type(
            "FakeWhatsAppService",
            (),
            {
                "get_status": lambda self: {
                    "status": "waiting_qr_scan",
                    "qr_image": "data:image/png;base64,cXI=",
                }
            },
        )()
        with patch("app.routers.whatsapp.whatsapp_service", fake_service):
            response = asyncio.run(get_pairing_qr())

        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.body, b"qr")
        self.assertEqual(response.headers["cache-control"], "no-store")


    def test_rename_loan_with_natural_or_typo_phrasing(self):
        expense = self.make_expense_service()
        expense.add_loan("Ali", 3000, loan_type="borrowed")
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"

        with patch("app.services.groq_service.expense_service", expense):
            res1 = assistant._execute_intent_action("rename loan to Noman", session_id="test")
            self.assertIn("Noman", res1)
            self.assertEqual(expense.list_active_loans()[0]["person"], "Noman")

            res2 = assistant._execute_intent_action("chagne hte name to noman. the loan", session_id="test")
            self.assertIn("Noman", res2)

    def test_financial_deposit_during_deadline_followup_is_not_saved_as_deadline(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
        ):
            assistant._execute_intent_action("task: go to university", session_id="wa-session")
            response = assistant._execute_intent_action("added 500 today", session_id="wa-session")

        self.assertIn("Cash Added", response)
        self.assertIsNone(memory.list_tasks()[0]["due_date"])
        self.assertEqual(expense.get_wallet_balance(), 500)

    def test_memory_service_sheet_sync_rejects_application_errors_even_with_http_200(self):
        memory = self.make_memory_service()
        memory.expense_config_file.write_text(json.dumps({"google_sheet_webhook": "https://example.test/webhook"}))
        response = MagicMock()
        response.ok = True
        response.status_code = 200
        response.json.return_value = {"status": "error", "error": "Unsupported action"}

        with patch("app.services.memory_service.requests.post", return_value=response):
            synced = memory._sync_to_google_sheet({"id": 1, "title": "Test Task", "type": "Task"})

        self.assertFalse(synced)


    def test_ai_add_task_without_deadline_prompts_interactively(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        self.set_ai_intent(assistant, "add_task", {"title": "work on PDC project", "due_date": None})

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            res = assistant.chat("task: work on PDC project", session_id="owner")

        tasks = memory.list_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["title"], "work on PDC project")
        self.assertIsNone(tasks[0]["due_date"])
        self.assertIn("What is the exact deadline?", res["response"])
        self.assertNotIn("Google Sheets", res["response"])

        # Follow-up with deadline
        self.set_ai_intent(assistant, "set_deadline", {"due_date": "2026-11-23"})
        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            followup = assistant.chat("23 deadline", session_id="owner")

        self.assertIn("2026-11-23", followup["response"])
        self.assertNotIn("Google Sheets", followup["response"])
        self.assertEqual(memory.list_tasks()[0]["due_date"], "2026-11-23")

    def test_ai_deadline_opt_out_with_none_or_skip(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()

        task = memory.add_task("Buy groceries")
        memory.set_pending_action(
            "owner",
            {
                "type": "set_task_deadline",
                "task_id": task["id"],
                "title": task["title"],
            },
        )
        self.set_ai_intent(assistant, "clear_deadline", {})

        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            res = assistant.chat("none", session_id="owner")

        self.assertIn("without a deadline", res["response"])
        self.assertIsNone(memory.list_tasks()[0]["due_date"])

    def test_ai_add_expense_and_add_cash_structured_execution(self):
        memory = self.make_memory_service()
        expense = self.make_expense_service()
        assistant = GroqService.__new__(GroqService)
        assistant.model = "test-model"
        assistant.fallback_model = "fallback-model"
        assistant.client = MagicMock()
        expense.set_wallet_balance(1000)

        # Add expense
        self.set_ai_intent(assistant, "add_expense", {"amount": 350, "title": "Biryani", "category": "Food"})
        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            exp_res = assistant.chat("spent 350 biryani", session_id="owner")

        self.assertIn("Expense Recorded", exp_res["response"])
        self.assertEqual(expense.get_wallet_balance(), 650)
        self.assertEqual(len(expense.get_transactions()), 1)

        # Add cash
        self.set_ai_intent(assistant, "add_cash", {"amount": 500, "note": "Pocket money"})
        with (
            patch("app.services.groq_service.memory_service", memory),
            patch("app.services.groq_service.expense_service", expense),
            patch.object(assistant, "_build_system_prompt", return_value="System prompt."),
        ):
            cash_res = assistant.chat("added 500 pocket money", session_id="owner")

        self.assertIn("Cash Added", cash_res["response"])
        self.assertEqual(expense.get_wallet_balance(), 1150)


if __name__ == "__main__":
    unittest.main()
