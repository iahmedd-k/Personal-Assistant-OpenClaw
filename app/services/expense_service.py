import calendar
import logging
import math
import re
import json
import requests
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional
from app.config import settings
from app.services.date_utils import parse_natural_date

logger = logging.getLogger(__name__)


class ExpenseService:
    def __init__(self):
        self.data_dir = settings.DATA_DIR
        self.expenses_file = self.data_dir / "expenses.json"
        self.config_file = self.data_dir / "expense_config.json"
        self.recurring_file = self.data_dir / "recurring_bills.json"
        self.wallet_file = self.data_dir / "wallet.json"
        self.loans_file = self.data_dir / "loans.json"
        self.due_payments_file = self.data_dir / "due_payments.json"
        self._init_storage()

    def _init_storage(self):
        if not self.expenses_file.exists():
            self.expenses_file.write_text("[]", encoding="utf-8")
        if not self.recurring_file.exists():
            self.recurring_file.write_text("[]", encoding="utf-8")
        if not self.loans_file.exists():
            self.loans_file.write_text("[]", encoding="utf-8")
        if not self.due_payments_file.exists():
            self.due_payments_file.write_text("[]", encoding="utf-8")
        if not self.wallet_file.exists():
            initial_wallet = {
                "cash_in_hand": 0.0,
                "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M")
            }
            self.wallet_file.write_text(json.dumps(initial_wallet, indent=2), encoding="utf-8")
        if not self.config_file.exists():
            default_config = {
                "google_sheet_webhook": "",
                "currency": "PKR",
                "sheet_name": "Finnaces",
                "monthly_budget": 25000.0,
                "auto_sync": True
            }
            self.config_file.write_text(json.dumps(default_config, indent=2), encoding="utf-8")

    @staticmethod
    def _read_json_file(file_path: Path, expected_type: type) -> Any:
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Unable to read valid JSON from {file_path.name}.") from exc
        if not isinstance(data, expected_type):
            raise ValueError(f"Invalid data in {file_path.name}: expected {expected_type.__name__}.")
        return data

    @staticmethod
    def _write_json_file(file_path: Path, data: Any) -> None:
        temp_file = file_path.with_suffix(file_path.suffix + ".tmp")
        temp_file.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        temp_file.replace(file_path)

    @staticmethod
    def _positive_amount(amount: float) -> float:
        try:
            value = float(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("Amount must be a positive number.") from exc
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Amount must be a positive finite number.")
        return value

    # Wallet (Cash in Hand) Management
    def get_wallet_balance(self) -> float:
        data = self._read_json_file(self.wallet_file, dict)
        try:
            balance = float(data["cash_in_hand"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Wallet data is missing a valid cash_in_hand amount.") from exc
        if not math.isfinite(balance):
            raise ValueError("Wallet balance must be finite.")
        return balance

    def set_wallet_balance(self, amount: float) -> float:
        try:
            amount = float(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("Wallet balance must be a non-negative number.") from exc
        if not math.isfinite(amount):
            raise ValueError("Wallet balance must be a finite number.")
        data = {
            "cash_in_hand": amount,
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M")
        }
        self._write_json_file(self.wallet_file, data)
        self._sync_financial_record(self._wallet_sheet_record(amount))
        return amount

    def adjust_wallet(self, delta: float) -> float:
        try:
            delta = float(delta)
        except (TypeError, ValueError) as exc:
            raise ValueError("Wallet adjustment must be a finite number.") from exc
        if not math.isfinite(delta):
            raise ValueError("Wallet adjustment must be a finite number.")
        current = self.get_wallet_balance()
        new_val = current + delta
        self.set_wallet_balance(new_val)
        return new_val

    def get_config(self) -> Dict[str, Any]:
        config = self._read_json_file(self.config_file, dict)
        config.setdefault("monthly_budget", 25000.0)
        return config

    def update_config(
        self,
        google_sheet_webhook: Optional[str] = None,
        currency: Optional[str] = None,
        auto_sync: Optional[bool] = None,
        monthly_budget: Optional[float] = None,
    ) -> Dict[str, Any]:
        cfg = self.get_config()
        if google_sheet_webhook is not None:
            cfg["google_sheet_webhook"] = google_sheet_webhook.strip()
        if currency is not None:
            normalized_currency = currency.strip().upper()
            if not normalized_currency:
                raise ValueError("Currency cannot be empty.")
            cfg["currency"] = normalized_currency
        if auto_sync is not None:
            cfg["auto_sync"] = bool(auto_sync)
        if monthly_budget is not None:
            cfg["monthly_budget"] = self._positive_amount(monthly_budget)
        self._write_json_file(self.config_file, cfg)
        return cfg

    def _read_expenses(self) -> List[Dict[str, Any]]:
        return self._read_json_file(self.expenses_file, list)

    def _write_expenses(self, data: List[Dict[str, Any]]):
        self._write_json_file(self.expenses_file, data)

    # Loans & Udhaar System
    def get_loans(self) -> List[Dict[str, Any]]:
        return self._read_json_file(self.loans_file, list)

    def _write_loans(self, loans: List[Dict[str, Any]]):
        self._write_json_file(self.loans_file, loans)

    def _link_transaction_to_loan(self, transaction_id: int, loan_id: int, action: str) -> None:
        expenses = self._read_expenses()
        for transaction in expenses:
            if transaction.get("id") == transaction_id:
                transaction["loan_id"] = loan_id
                transaction["loan_action"] = action
                self._write_expenses(expenses)
                return
        raise ValueError(f"Transaction {transaction_id} was not saved.")

    def add_loan(
        self,
        person: str,
        amount: float,
        loan_type: str = "borrowed",
        due_date: Optional[str] = None,
        record_transaction: bool = True,
    ) -> Dict[str, Any]:
        """
        loan_type: 'borrowed' (Ahmed took money -> wallet cash increases)
                   'lent' (Ahmed gave loan to someone -> wallet cash decreases)
        """
        amount = self._positive_amount(amount)
        person_clean = person.strip().title()
        if not person_clean:
            raise ValueError("A person's name is required for a loan.")
        normalized_type = loan_type.strip().lower()
        if normalized_type not in {"borrowed", "lent"}:
            raise ValueError("Loan type must be 'borrowed' or 'lent'.")
        parsed_due_date = parse_natural_date(due_date) if due_date else None
        if due_date and parsed_due_date is None:
            raise ValueError("Please provide a recognizable due date.")
        normalized_due_date = parsed_due_date.isoformat() if parsed_due_date else None

        loans = self.get_loans()
        new_id = (max([l.get("id", 0) for l in loans]) + 1) if loans else 1

        loan_item = {
            "id": new_id,
            "person": person_clean,
            "amount": amount,
            "type": normalized_type,
            "due_date": normalized_due_date,
            "due_date_iso": normalized_due_date,
            "amount_repaid": 0.0,
            "amount_left": amount,
            "status": "Active",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M")
        }
        loans.append(loan_item)
        self._write_loans(loans)

        if record_transaction:
            tx_type = "Income" if normalized_type == "borrowed" else "Expense"
            description = (
                f"Borrowed from {person_clean}"
                if normalized_type == "borrowed"
                else f"Lent loan to {person_clean}"
            )
            transaction = self.add_transaction(
                amount=amount,
                category="Loans & Udhaar",
                description=description,
                type=tx_type,
            )
            self._link_transaction_to_loan(transaction["id"], new_id, "created")

        self._sync_financial_record(self._loan_sheet_record(loan_item, self.get_wallet_balance()))
        return loan_item

    def update_loan_due_date(self, loan_id: int, due_date: str) -> Optional[Dict[str, Any]]:
        cleaned_due_date = due_date.strip()
        if not cleaned_due_date:
            raise ValueError("A loan due date cannot be empty.")
        parsed_due_date = parse_natural_date(cleaned_due_date)
        if parsed_due_date is None:
            raise ValueError("Please provide a recognizable due date.")
        loans = self.get_loans()
        target = None
        if loan_id > 0:
            for l in loans:
                if l.get("id") == loan_id:
                    target = l
                    break
        else:
            # Pick latest active loan without due date
            for l in reversed(loans):
                if l.get("status") == "Active" and not l.get("due_date"):
                    target = l
                    break

        if target:
            target["due_date"] = cleaned_due_date
            target["due_date_iso"] = parsed_due_date.isoformat() if parsed_due_date else None
            self._write_loans(loans)
            self._sync_financial_record(self._loan_sheet_record(target, self.get_wallet_balance()))
            return target
        return None

    def update_loan(
        self,
        loan_id: int,
        person: Optional[str] = None,
        amount: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        loans = self.get_loans()
        target = next(
            (loan for loan in loans if loan.get("id") == loan_id and loan.get("status") == "Active"),
            None,
        )
        if not target:
            return None
        if person is not None:
            clean_person = person.strip().title()
            if not clean_person:
                raise ValueError("A person's name cannot be empty.")
            target["person"] = clean_person
        if amount is not None:
            new_amount = self._positive_amount(amount)
            repaid = float(target.get("amount_repaid", 0))
            if new_amount < repaid:
                raise ValueError("The new loan amount cannot be less than the amount already repaid.")
            target["amount"] = new_amount
            target["amount_left"] = new_amount - repaid
            target["last_corrected_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        self._write_loans(loans)
        self._sync_financial_record(self._loan_sheet_record(target, self.get_wallet_balance()))
        return target

    def get_pending_due_date_loan(self) -> Optional[Dict[str, Any]]:
        loans = self.get_loans()
        for l in reversed(loans):
            if l.get("status") == "Active" and not l.get("due_date"):
                return l
        return None

    def repay_loan(
        self,
        person: Optional[str],
        amount: float,
        loan_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        loans = self.get_loans()
        amount = self._positive_amount(amount)
        if loan_type not in (None, "borrowed", "lent"):
            raise ValueError("Loan type must be 'borrowed' or 'lent'.")
        active_loans = [loan for loan in loans if loan.get("status") == "Active"]
        if loan_type:
            active_loans = [loan for loan in active_loans if loan.get("type") == loan_type]
        if person:
            person_clean = person.strip().casefold()
            matches = [
                loan for loan in active_loans
                if loan.get("person", "").strip().casefold() == person_clean
            ]
        else:
            matches = active_loans
        if len(matches) != 1:
            return None

        target = matches[0]
        paid = min(amount, target.get("amount_left", amount))
        target["amount_repaid"] = target.get("amount_repaid", 0.0) + paid
        target["amount_left"] = max(0.0, target["amount"] - target["amount_repaid"])
        if target["amount_left"] == 0:
            target["status"] = "Settled"
        self._write_loans(loans)

        if target.get("type") == "borrowed":
            transaction = self.add_transaction(
                amount=paid,
                category="Loan Repayment",
                description=f"Repaid loan to {target['person']}",
                type="Expense",
            )
        else:
            transaction = self.add_transaction(
                amount=paid,
                category="Loan Recovered",
                description=f"Received loan return from {target['person']}",
                type="Income",
            )
        self._link_transaction_to_loan(transaction["id"], target["id"], "repayment")
        self._sync_financial_record(self._loan_sheet_record(target, self.get_wallet_balance()))

        return {
            "loan": target,
            "paid_amount": paid,
            "amount_left": target["amount_left"],
            "wallet_balance": self.get_wallet_balance(),
            "synced_to_sheet": transaction.get("synced_to_sheet", False),
        }

    def list_active_loans(self) -> List[Dict[str, Any]]:
        loans = self.get_loans()
        return [l for l in loans if l.get("status") == "Active"]

    # Recurring Commitments / Bills API
    def get_recurring_bills(self) -> List[Dict[str, Any]]:
        return self._read_json_file(self.recurring_file, list)

    def add_recurring_bill(self, title: str, amount: float, due_day: int = 1, category: str = "Recurring Commitment") -> Dict[str, Any]:
        title = title.strip()
        if not title:
            raise ValueError("A recurring bill needs a title.")
        amount = self._positive_amount(amount)
        try:
            due_day = int(due_day)
        except (TypeError, ValueError) as exc:
            raise ValueError("A recurring bill due day must be between 1 and 31.") from exc
        if not 1 <= due_day <= 31:
            raise ValueError("A recurring bill due day must be between 1 and 31.")
        bills = self.get_recurring_bills()
        new_id = (max([b.get("id", 0) for b in bills]) + 1) if bills else 1
        bill = {
            "id": new_id,
            "title": title,
            "amount": amount,
            "due_day": due_day,
            "category": category,
            "active": True,
        }
        bills.append(bill)
        self._write_json_file(self.recurring_file, bills)
        self._sync_financial_record(self._recurring_bill_sheet_record(bill, self.get_wallet_balance()))
        return bill

    def update_recurring_bill(
        self,
        bill_id: int,
        amount: Optional[float] = None,
        due_day: Optional[int] = None,
        active: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        bills = self.get_recurring_bills()
        target = next((bill for bill in bills if bill.get("id") == bill_id), None)
        if not target:
            return None
        if amount is not None:
            target["amount"] = self._positive_amount(amount)
        if due_day is not None:
            try:
                normalized_day = int(due_day)
            except (TypeError, ValueError) as exc:
                raise ValueError("A recurring bill due day must be between 1 and 31.") from exc
            if not 1 <= normalized_day <= 31:
                raise ValueError("A recurring bill due day must be between 1 and 31.")
            target["due_day"] = normalized_day
        if active is not None:
            target["active"] = bool(active)
        self._write_json_file(self.recurring_file, bills)
        self._sync_financial_record(self._recurring_bill_sheet_record(target, self.get_wallet_balance()))
        return target

    def delete_recurring_bill(self, bill_id: int) -> bool:
        bills = self.get_recurring_bills()
        target = next((bill for bill in bills if bill.get("id") == bill_id), None)
        if target is None:
            return False
        remaining = [bill for bill in bills if bill.get("id") != bill_id]
        self._write_json_file(self.recurring_file, remaining)
        self._sync_financial_record(
            self._recurring_bill_sheet_record(target, self.get_wallet_balance(), status="Removed")
        )
        return True

    def add_due_payment(
        self,
        title: str,
        amount: float,
        due_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("A due payment needs a title.")
        amount = self._positive_amount(amount)
        parsed_date = parse_natural_date(due_date) if due_date else None
        payments = self._read_json_file(self.due_payments_file, list)
        new_id = max((item.get("id", 0) for item in payments), default=0) + 1
        payment = {
            "id": new_id,
            "title": clean_title,
            "amount": amount,
            "due_date": parsed_date.isoformat() if parsed_date else None,
            "due_date_text": due_date,
            "status": "Pending",
            "created_at": datetime.now().isoformat(),
        }
        payments.append(payment)
        self._write_json_file(self.due_payments_file, payments)
        self._sync_financial_record(self._due_payment_sheet_record(payment, self.get_wallet_balance()))
        return payment

    def list_due_payments(self, include_paid: bool = False) -> List[Dict[str, Any]]:
        payments = self._read_json_file(self.due_payments_file, list)
        if include_paid:
            return payments
        return [item for item in payments if item.get("status", "Pending") == "Pending"]

    def mark_due_payment_paid(self, payment_id: int) -> Optional[Dict[str, Any]]:
        payments = self._read_json_file(self.due_payments_file, list)
        target = next((item for item in payments if item.get("id") == payment_id), None)
        if not target:
            return None
        target["status"] = "Paid"
        target["paid_at"] = datetime.now().isoformat()
        self._write_json_file(self.due_payments_file, payments)
        self._sync_financial_record(self._due_payment_sheet_record(target, self.get_wallet_balance()))
        return target

    def get_upcoming_deadlines(self) -> List[Dict[str, Any]]:
        bills = self.get_recurring_bills()
        today = datetime.now().date()
        
        results = []
        for b in bills:
            if b.get("active", True) is not True:
                continue
            due_day = int(b.get("due_day", 1))
            if not 1 <= due_day <= 31:
                raise ValueError(f"Recurring bill {b.get('id', '?')} has an invalid due day.")
            year, month = today.year, today.month
            effective_due_day = min(due_day, calendar.monthrange(year, month)[1])
            due_date = today.replace(day=effective_due_day)
            if due_date < today:
                month = 1 if month == 12 else month + 1
                year = year + 1 if today.month == 12 else year
                effective_due_day = min(due_day, calendar.monthrange(year, month)[1])
                due_date = today.replace(year=year, month=month, day=effective_due_day)
            days_left = (due_date - today).days
            
            results.append({
                "title": b["title"],
                "amount": b["amount"],
                "due_day": due_day,
                "due_date": due_date.isoformat(),
                "days_left": days_left,
                "status": "urgent" if days_left <= 3 else "upcoming"
            })
        results.sort(key=lambda x: x["days_left"])
        return results

    def categorize(self, text: str) -> str:
        lower = text.lower()
        if any(w in lower for w in ["petrol", "fuel", "uber", "careem", "indrive", "bike", "bus", "transport", "van", "metro"]):
            return "Transport / Fuel"
        if any(w in lower for w in ["burger", "pizza", "food", "lunch", "dinner", "breakfast", "chai", "tea", "coffee", "canteen", "biryani", "snack", "cafe", "samosa", "roll"]):
            return "Food & Dining"
        if any(w in lower for w in ["book", "fee", "tuition", "photocopy", "print", "assignment", "stationery", "course", "exam", "lab"]):
            return "University & Education"
        if any(w in lower for w in ["rent", "hostel", "room", "flat", "apartment"]):
            return "Housing / Rent"
        if any(w in lower for w in ["mobile", "package", "internet", "bill", "recharge", "load", "electricity"]):
            return "Bills & Utilities"
        if any(w in lower for w in ["loan", "borrow", "udhaar", "karza"]):
            return "Loans & Udhaar"
        if any(w in lower for w in ["allowance", "pocket money", "salary", "stipend", "freelance", "profit", "deposit", "added"]):
            return "Income / Allowance"
        if any(w in lower for w in ["cloth", "shirt", "pant", "shoes", "shopping", "gift"]):
            return "Shopping / Personal"
        return "General"

    def add_transaction(
        self,
        amount: float,
        category: Optional[str] = None,
        description: str = "",
        type: str = "Expense",
        date: Optional[str] = None,
        update_wallet: bool = True
    ) -> Dict[str, Any]:
        """Records a new expense or income transaction, auto-syncing to Google Sheets and updating wallet."""
        amount = self._positive_amount(amount)
        if not isinstance(type, str) or not type.strip():
            raise ValueError("Transaction type must be 'Income' or 'Expense'.")
        tx_type = type.strip().capitalize()
        if tx_type not in {"Income", "Expense"}:
            raise ValueError("Transaction type must be 'Income' or 'Expense'.")

        description = description.strip() if isinstance(description, str) else ""
        category = category.strip() if isinstance(category, str) else ""
        if not description and not category:
            raise ValueError("A transaction needs a description or category.")
        if not category:
            category = self.categorize(description)
        if not description:
            description = category

        expenses = self._read_expenses()
        new_id = (max([e.get("id", 0) for e in expenses]) + 1) if expenses else 1
        
        now = datetime.now()
        date_str = date or now.strftime("%Y-%m-%d %H:%M")

        wallet_delta = 0.0
        if update_wallet:
            if tx_type == "Income":
                wallet_delta = amount
            else:
                wallet_delta = -amount
            self.adjust_wallet(wallet_delta)

        current_wallet = self.get_wallet_balance()

        item = {
            "id": new_id,
            "date": date_str,
            "amount": amount,
            "category": category,
            "description": description,
            "type": tx_type,
            "balance": current_wallet,
            "wallet_delta": wallet_delta,
            "synced_to_sheet": False
        }

        cfg = self.get_config()
        if cfg.get("auto_sync") and cfg.get("google_sheet_webhook"):
            synced = self._send_to_google_sheet(item, cfg["google_sheet_webhook"])
            item["synced_to_sheet"] = synced

        expenses.insert(0, item)
        self._write_expenses(expenses)
        return item

    def _post_to_google_sheet(
        self,
        payload: Dict[str, Any],
        webhook_url: str,
        expected_records: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        response = requests.post(
            webhook_url,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
        if not response.ok:
            raise RuntimeError(f"Google Sheets returned HTTP {response.status_code}.")
        try:
            result = response.json()
        except ValueError as exc:
            raise RuntimeError("Google Sheets returned a non-JSON response.") from exc
        if not isinstance(result, dict) or result.get("status") != "success":
            error = result.get("error") if isinstance(result, dict) else None
            raise RuntimeError(f"Google Sheets rejected the sync: {error or 'invalid response'}.")
        if result.get("target_tab") != "Finnaces":
            raise RuntimeError("Google Sheets reported an unexpected target tab.")
        results = result.get("results")
        expected_ids = [str(record["record_id"]) for record in expected_records]
        if (
            not isinstance(results, list)
            or len(results) != len(expected_ids)
            or not all(isinstance(item, dict) for item in results)
            or [str(item.get("record_id")) for item in results] != expected_ids
        ):
            raise RuntimeError("Google Sheets did not confirm every requested record.")
        return result

    def _send_to_google_sheet(self, item: Dict[str, Any], webhook_url: str) -> bool:
        """Idempotently upserts a transaction through the Google Apps Script webhook."""
        try:
            record = self._transaction_sheet_record(item)
            self._post_to_google_sheet(
                {"action": "upsert", "record": record},
                webhook_url,
                [record],
            )
            return True
        except Exception as exc:
            logger.warning("Google Sheets transaction sync failed (%s).", type(exc).__name__)
            return False

    def _transaction_sheet_record(self, item: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "record_id": f"transaction:{item['id']}",
            "date": item.get("date"),
            "category": item.get("category", "General"),
            "description": item.get("description", ""),
            "amount": item["amount"],
            "type": item.get("type", "Expense"),
            "balance": item.get("balance", self.get_wallet_balance()),
            "status": item.get("sheet_status", "Recorded"),
        }

    def _loan_sheet_record(self, loan: Dict[str, Any], wallet_balance: float) -> Dict[str, Any]:
        loan_type = loan.get("type", "borrowed")
        due_date = loan.get("due_date")
        person = loan.get("person", "")
        description = (
            f"Outstanding borrowed loan — {person} "
            f"(due {due_date}; ledger loan #{loan['id']}; no cash movement)"
            if loan_type == "borrowed"
            else f"Lent loan to {person}"
        )
        return {
            "record_id": f"loan:{loan['id']}",
            "date": loan.get("created_at"),
            "category": "Loans & Udhaar",
            "description": description,
            "amount": loan.get("amount", loan.get("amount_left", 0)),
            "type": "Loan Liability" if loan_type == "borrowed" else "Loan Receivable",
            "balance": wallet_balance,
            "status": loan.get("status", "Active"),
            "due_date": loan.get("due_date"),
            "person": loan.get("person"),
            "direction": loan_type,
            "amount_repaid": loan.get("amount_repaid", 0),
            "amount_left": loan.get("amount_left", loan.get("amount", 0)),
        }

    @staticmethod
    def _due_payment_sheet_record(payment: Dict[str, Any], wallet_balance: float) -> Dict[str, Any]:
        due_date = payment.get("due_date") or "date not set"
        title = payment.get("title", "")
        status = payment.get("status", "Pending")
        description = (
            f"Unpaid one-time payment — {title} "
            f"(due {due_date}; ledger payment #{payment['id']}; not yet paid)"
            if status == "Pending"
            else f"One-time payment — {title}"
        )
        return {
            "record_id": f"due_payment:{payment['id']}",
            "date": payment.get("created_at"),
            "category": "Due Payments",
            "description": description,
            "amount": payment["amount"],
            "type": "Upcoming Payment" if status == "Pending" else "Due Payment",
            "balance": wallet_balance,
            "status": status,
            "due_date": payment.get("due_date"),
        }

    @staticmethod
    def _wallet_sheet_record(wallet_balance: float) -> Dict[str, Any]:
        return {
            "record_id": "wallet:current",
            "date": datetime.now().isoformat(),
            "category": "Wallet",
            "description": "Current cash-in-hand snapshot",
            "amount": wallet_balance,
            "type": "Wallet Snapshot",
            "balance": wallet_balance,
            "status": "Current",
        }

    def _recurring_bill_sheet_record(
        self,
        bill: Dict[str, Any],
        wallet_balance: float,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        active = bill.get("active", True) is True and status != "Removed"
        return {
            "record_id": f"recurring_bill:{bill['id']}",
            "date": bill.get("created_at"),
            "category": bill.get("category", "Recurring Commitment"),
            "description": bill.get("title", ""),
            "amount": bill["amount"],
            "type": "Recurring Bill",
            "balance": wallet_balance,
            "status": status or ("Active" if active else "Inactive"),
            "due_date": f"Monthly on day {bill['due_day']}",
        }

    def _sync_financial_record(self, record: Dict[str, Any], webhook_url: Optional[str] = None) -> bool:
        config = self.get_config()
        target_url = webhook_url or str(config.get("google_sheet_webhook", "")).strip()
        if not config.get("auto_sync") or not target_url:
            return False
        try:
            self._post_to_google_sheet(
                {"action": "upsert", "record": record},
                target_url,
                [record],
            )
            return True
        except Exception as exc:
            logger.warning(
                "Google Sheets financial record sync failed (%s).",
                type(exc).__name__,
            )
            return False

    def sync_all_financial_data(self) -> Dict[str, Any]:
        """Upserts the current wallet and financial ledgers without deleting sheet history."""
        config = self.get_config()
        webhook_url = str(config.get("google_sheet_webhook", "")).strip()
        if not webhook_url:
            raise ValueError("Google Sheets webhook is not configured.")

        wallet_balance = self.get_wallet_balance()
        transactions = self._read_expenses()
        loans = self.get_loans()
        due_payments = self.list_due_payments(include_paid=True)
        recurring_bills = self.get_recurring_bills()
        records: List[Dict[str, Any]] = []
        record_types: Dict[str, str] = {}

        for transaction in transactions:
            record = self._transaction_sheet_record(transaction)
            record["balance"] = transaction.get("balance", wallet_balance)
            records.append(record)
            record_id = record["record_id"]
            record_types[record_id] = "transaction"

        for loan in loans:
            record = self._loan_sheet_record(loan, wallet_balance)
            records.append(record)
            record_id = record["record_id"]
            record_types[record_id] = "loan"

        for payment in due_payments:
            record = self._due_payment_sheet_record(payment, wallet_balance)
            records.append(record)
            record_id = record["record_id"]
            record_types[record_id] = "due_payment"

        for bill in recurring_bills:
            record = self._recurring_bill_sheet_record(bill, wallet_balance)
            records.append(record)
            record_id = record["record_id"]
            record_types[record_id] = "recurring_bill"

        records.append(self._wallet_sheet_record(wallet_balance))
        record_types["wallet:current"] = "wallet"

        results = []
        batch_size = 200
        for offset in range(0, len(records), batch_size):
            batch = records[offset:offset + batch_size]
            response = self._post_to_google_sheet(
                {"action": "upsert_batch", "records": batch},
                webhook_url,
                batch,
            )
            results.extend(response["results"])

        for transaction in transactions:
            transaction["synced_to_sheet"] = True
        self._write_expenses(transactions)

        counts: Dict[str, int] = {}
        for record_type in record_types.values():
            counts[record_type] = counts.get(record_type, 0) + 1
        return {
            "target_tab": "Finnaces",
            "synced_records": len(results),
            "record_counts": counts,
            "results": results,
        }

    def delete_transaction(self, tx_id: int) -> bool:
        expenses = self._read_expenses()
        transaction = next((item for item in expenses if item.get("id") == tx_id), None)
        if transaction is None:
            return False

        loans = self.get_loans()
        loan_id = transaction.get("loan_id")
        loan_for_sheet = None
        if loan_id is not None:
            loan = next((item for item in loans if item.get("id") == loan_id), None)
            if loan is None:
                raise ValueError("This transaction refers to a missing loan; it was not deleted.")
            if transaction.get("loan_action") == "created":
                if loan.get("amount_repaid", 0) > 0:
                    raise ValueError("A loan with repayments cannot be deleted from its original transaction.")
                loan_for_sheet = dict(loan)
                loan_for_sheet["status"] = "Voided"
                loans.remove(loan)
            elif transaction.get("loan_action") == "repayment":
                paid = float(transaction["amount"])
                loan["amount_repaid"] = max(0.0, float(loan.get("amount_repaid", 0)) - paid)
                loan["amount_left"] = max(0.0, float(loan["amount"]) - loan["amount_repaid"])
                loan["status"] = "Active" if loan["amount_left"] > 0 else "Settled"
                loan_for_sheet = dict(loan)
            else:
                raise ValueError("This loan transaction cannot be safely reversed.")
        elif transaction.get("category") in {"Loans & Udhaar", "Loan Repayment", "Loan Recovered"}:
            raise ValueError("This older loan transaction cannot be safely reversed automatically.")

        wallet_delta = transaction.get("wallet_delta")
        if wallet_delta is None:
            amount = self._positive_amount(transaction["amount"])
            wallet_delta = amount if transaction.get("type") == "Income" else -amount
        wallet_delta = float(wallet_delta)
        if not math.isfinite(wallet_delta):
            raise ValueError("The transaction has an invalid wallet adjustment and was not deleted.")

        if loan_id is not None:
            self._write_loans(loans)
        if wallet_delta:
            self.adjust_wallet(-wallet_delta)
        expenses.remove(transaction)
        self._write_expenses(expenses)
        transaction_for_sheet = dict(transaction)
        transaction_for_sheet["sheet_status"] = "Voided"
        self._sync_financial_record(self._transaction_sheet_record(transaction_for_sheet))
        if loan_for_sheet is not None:
            self._sync_financial_record(
                self._loan_sheet_record(loan_for_sheet, self.get_wallet_balance())
            )
        return True

    def delete_last_transaction(self) -> Optional[Dict[str, Any]]:
        expenses = self._read_expenses()
        if not expenses:
            return None
        last_tx = expenses[0]
        if self.delete_transaction(last_tx["id"]):
            return last_tx
        return None

    @staticmethod
    def _is_clearable_expense(item: Dict[str, Any]) -> bool:
        protected_loan_categories = {"Loans & Udhaar", "Loan Repayment", "Loan Recovered"}
        return (
            item.get("type", "Expense") == "Expense"
            and item.get("loan_id") is None
            and item.get("category") not in protected_loan_categories
        )

    def count_clearable_expenses(self) -> int:
        return sum(1 for item in self._read_expenses() if self._is_clearable_expense(item))

    def clear_all_expenses(self) -> int:
        expenses = self._read_expenses()
        retained = [item for item in expenses if not self._is_clearable_expense(item)]
        count = len(expenses) - len(retained)
        if count:
            self._write_expenses(retained)
            for item in expenses:
                if self._is_clearable_expense(item):
                    voided = dict(item)
                    voided["sheet_status"] = "Voided"
                    self._sync_financial_record(self._transaction_sheet_record(voided))
        return count

    def get_summary(self) -> Dict[str, Any]:
        """Calculates current financial totals: wallet cash in hand, active loans, and recent activity."""
        expenses = self._read_expenses()
        cfg = self.get_config()
        currency = cfg.get("currency", "PKR")

        total_expense = sum(e["amount"] for e in expenses if e.get("type", "Expense") == "Expense")
        total_income = sum(e["amount"] for e in expenses if e.get("type") == "Income")
        wallet_balance = self.get_wallet_balance()

        active_loans = self.list_active_loans()
        total_borrowed_debt = sum(l["amount_left"] for l in active_loans if l.get("type") == "borrowed")
        total_lent_receivable = sum(l["amount_left"] for l in active_loans if l.get("type") == "lent")

        category_breakdown = {}
        for e in expenses:
            if e.get("type") == "Expense":
                cat = e.get("category", "General")
                category_breakdown[cat] = category_breakdown.get(cat, 0.0) + e["amount"]

        upcoming_bills = self.get_upcoming_deadlines()
        upcoming_total = sum(b["amount"] for b in upcoming_bills)
        due_payments = self.list_due_payments()
        due_payments_total = sum(item["amount"] for item in due_payments)

        return {
            "currency": currency,
            "wallet_balance": wallet_balance,
            "monthly_budget": cfg.get("monthly_budget", 25000.0),
            "total_income": total_income,
            "total_expense": total_expense,
            "active_loans": active_loans,
            "total_borrowed_debt": total_borrowed_debt,
            "total_lent_receivable": total_lent_receivable,
            "category_breakdown": category_breakdown,
            "transaction_count": len(expenses),
            "upcoming_bills": upcoming_bills,
            "upcoming_bills_total": upcoming_total,
            "due_payments": due_payments,
            "due_payments_total": due_payments_total,
            "google_sheet_connected": bool(cfg.get("google_sheet_webhook"))
        }

    def get_transactions(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self._read_expenses()[:limit]

    def get_daily_summary(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        day = target_date or datetime.now().strftime("%Y-%m-%d")
        transactions = [
            item
            for item in self._read_expenses()
            if isinstance(item.get("date"), str) and item["date"].startswith(day)
        ]
        expenses = [item for item in transactions if item.get("type") == "Expense"]
        income = [item for item in transactions if item.get("type") == "Income"]
        return {
            "date": day,
            "expenses": expenses,
            "income": income,
            "total_expense": sum(float(item["amount"]) for item in expenses),
            "total_income": sum(float(item["amount"]) for item in income),
        }

    def parse_natural_expenses(self, text: str) -> Optional[Dict[str, Any]]:
        message = text.strip()
        if not re.search(
            r"\b(?:expenses?|expanses?|expases|spent|kharcha)\b",
            message,
            re.IGNORECASE,
        ):
            return None
        matches = list(re.finditer(
            r"(?<![\w.])(?P<amount>(?:\d{1,3}(?:,\d{3})+|\d+)"
            r"(?:\.\d{1,2})?[kKmM]?)(?![\w])",
            message,
        ))
        if len(matches) < 2:
            return None

        prefix = message[:matches[0].start()]
        relative_day = re.search(r"\b(yesterday|today|tomorrow)\b", prefix, re.IGNORECASE)
        transaction_date = None
        if relative_day:
            transaction_date = parse_natural_date(relative_day.group(1)).isoformat()

        entries = []
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(message)
            description = message[match.end():end]
            description = re.sub(r"^[\s,;:.-]+|[\s,;.!?-]+$", "", description)
            description = re.sub(r"^(?:and|then)\s+", "", description, flags=re.IGNORECASE)
            if not description:
                return None
            raw_amount = match.group("amount")
            normalized = raw_amount.replace(",", "").strip().casefold()
            multiplier = 1000 if normalized.endswith("k") else 1000000 if normalized.endswith("m") else 1
            if multiplier != 1:
                normalized = normalized[:-1].strip()
            try:
                amount = self._positive_amount(float(normalized) * multiplier)
            except ValueError:
                return {"type": "InvalidAmount", "amount": raw_amount}
            entries.append({"amount": amount, "description": description})

        transactions = [
            self.add_transaction(
                amount=entry["amount"],
                description=entry["description"],
                type="Expense",
                date=transaction_date,
            )
            for entry in entries
        ]
        return {
            "type": "Expenses",
            "entries": [
                {
                    "amount": transaction["amount"],
                    "description": transaction["description"],
                    "category": transaction["category"],
                    "synced_to_sheet": transaction["synced_to_sheet"],
                }
                for transaction in transactions
            ],
            "total": sum(transaction["amount"] for transaction in transactions),
            "wallet_balance": self.get_wallet_balance(),
            "transaction_date": transaction_date,
            "synced_count": sum(1 for transaction in transactions if transaction["synced_to_sheet"]),
        }

    def delete_orphaned_loan_transactions(self, person: str) -> int:
        clean_person = " ".join(person.casefold().split())
        if not clean_person:
            raise ValueError("A person's name is required.")
        expenses = self._read_expenses()
        retained = []
        removed = 0
        for item in expenses:
            description = " ".join(str(item.get("description", "")).casefold().split())
            expected_description = f"borrowed from {clean_person}"
            if (
                item.get("category") == "Loans & Udhaar"
                and item.get("type") == "Income"
                and item.get("loan_id") is None
                and description == expected_description
            ):
                removed += 1
            else:
                retained.append(item)
        if removed:
            self._write_expenses(retained)
        return removed

    def delete_loan_record(self, loan_id: int) -> Dict[str, Any]:
        loans = self.get_loans()
        target = next((loan for loan in loans if loan.get("id") == loan_id), None)
        if not target:
            return {"deleted": False, "wallet_adjusted": False}
        if float(target.get("amount_repaid", 0)) > 0:
            raise ValueError("This loan has repayments; reverse those first before deleting it.")

        expenses = self._read_expenses()
        linked = [
            item for item in expenses
            if item.get("loan_id") == loan_id and item.get("loan_action") == "created"
        ]
        if linked:
            if len(linked) != 1:
                raise ValueError("This loan has multiple creation transactions; it was not deleted.")
            if not self.delete_transaction(linked[0]["id"]):
                raise ValueError("The loan transaction could not be safely reversed.")
            return {"deleted": True, "wallet_adjusted": True}

        self._write_loans([loan for loan in loans if loan.get("id") != loan_id])
        return {"deleted": True, "wallet_adjusted": False}

    def format_expense_summary_for_ai(self) -> str:
        s = self.get_summary()
        curr = s["currency"]
        recent = self.get_transactions(limit=6)
        upcoming = s.get("upcoming_bills", [])
        due_payments = s.get("due_payments", [])
        active_loans = s.get("active_loans", [])
        
        lines = [
            f"Current Cash in Hand (Wallet): {curr} {s['wallet_balance']:,.0f}",
            f"Total Historical Expenses Logged: {curr} {s['total_expense']:,.0f}"
        ]

        if active_loans:
            lines.append("Active Loans & Udhaar:")
            for l in active_loans:
                loan_direction = "You owe" if l["type"] == "borrowed" else "Owes you"
                dl = f" (Due: {l['due_date']})" if l.get("due_date") else " (No due date set)"
                lines.append(f"  • {l['person']}: {loan_direction} {curr} {l['amount_left']:,.0f}{dl}")

        if due_payments:
            lines.append("One-off Payments Due:")
            for payment in due_payments:
                due = payment.get("due_date") or payment.get("due_date_text") or "No due date set"
                lines.append(f"  • {payment['title']}: {curr} {payment['amount']:,.0f} (Due: {due})")

        if upcoming:
            lines.append("Upcoming Recurring Deadlines & Commitments:")
            for u in upcoming:
                lines.append(f"  • {u['title']}: {curr} {u['amount']:,.0f} (Due on day {u['due_day']}, in {u['days_left']} days)")

        if recent:
            lines.append("Recent Transactions:")
            for r in recent:
                type_sign = "-" if r.get("type") == "Expense" else "+"
                lines.append(f"  • {r['date'].split(' ')[0]}: {r['description']} ({type_sign}{curr} {r['amount']:,.0f})")
        return "\n".join(lines)

    def parse_natural_expense(self, text: str) -> Optional[Dict[str, Any]]:
        message = text.strip()
        if not message:
            return None

        number = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?[kKmM]?"

        def parse_amount(raw_amount: str) -> Optional[float]:
            try:
                normalized = raw_amount.replace(",", "").strip().casefold()
                multiplier = 1
                if normalized.endswith("k"):
                    multiplier = 1000
                    normalized = normalized[:-1].strip()
                elif normalized.endswith("m"):
                    multiplier = 1000000
                    normalized = normalized[:-1].strip()
                return self._positive_amount(float(normalized) * multiplier)
            except ValueError:
                return None

        def invalid_amount(raw_amount: str) -> Dict[str, Any]:
            return {"type": "InvalidAmount", "amount": raw_amount}

        if re.search(
            r"\b(?:wallet|cash|balance)\b.*\band\b.*\bloan\b"
            r"|\bloan\b.*\band\b.*\b(?:wallet|cash|balance)\b",
            message,
            re.IGNORECASE,
        ):
            return {"type": "CombinedFinancialUpdateNeedsClarification"}

        set_balance_patterns = (
            rf"\b(?:(?:my|current)\s+)?(?:cash(?:\s+in\s+hand)?|wallet(?:\s+cash|\s+balance)?|balance)"
            rf"\s+(?:is|to|at)\s*(?:rs\.?|pkr)?\s*(?P<amount>{number})\b",
            rf"\b(?:set|change|update)\s+(?:(?:my|the|current)\s+)?"
            rf"(?:cash(?:\s+in\s+hand)?|wallet(?:\s+cash|\s+balance)?|balance)\s+"
            rf"(?:to|at)\s*(?:rs\.?|pkr)?\s*(?P<amount>{number})\b",
            rf"\b(?:my balance is|set balance to|current balance is|balance is|i have)\s*"
            rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})\s*"
            rf"(?:in balance|in my pocket|in wallet|cash)?\b",
        )
        set_balance_match = next(
            (match for pattern in set_balance_patterns
             if (match := re.search(pattern, message, re.IGNORECASE))),
            None,
        )
        if set_balance_match:
            amount = parse_amount(set_balance_match.group("amount"))
            if amount is None:
                return invalid_amount(set_balance_match.group("amount"))
            self.set_wallet_balance(amount)
            return {"type": "WalletSet", "amount": amount}

        incoming_repayment = re.search(
            rf"\b(?:received|got\s+back|recovered)\s*(?:rs\.?|pkr)?\s*"
            rf"(?P<amount>{number})\s+from\s+"
            rf"(?P<person>[A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*)?)",
            message,
            re.IGNORECASE,
        )
        if not incoming_repayment:
            incoming_repayment = re.search(
                rf"\b(?P<person>[A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*)?)\s+"
                rf"(?:repaid|returned|paid\s+back)\s*(?:rs\.?|pkr)?\s*"
                rf"(?P<amount>{number})",
                message,
                re.IGNORECASE,
            )

        repay_match = re.search(
            rf"\b(?P<verb>repaid|repay|paid\s+back|returned|wapis\s+dia|paid)\s*"
            rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})"
            rf"(?:\s+(?:to|for)\s+(?P<person>[A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*)?))?",
            message,
            re.IGNORECASE,
        )
        if incoming_repayment:
            person = incoming_repayment.group("person").strip()
            amount = parse_amount(incoming_repayment.group("amount"))
            if amount is None:
                return invalid_amount(incoming_repayment.group("amount"))
            repayment = self.repay_loan(person=person, amount=amount, loan_type="lent")
            if repayment:
                return {
                    "type": "LoanRepaid",
                    "person": repayment["loan"]["person"],
                    "paid_amount": repayment["paid_amount"],
                    "amount_left": repayment["amount_left"],
                    "wallet_balance": repayment["wallet_balance"],
                    "synced_to_sheet": repayment["synced_to_sheet"],
                }
            return {"type": "LoanRepaymentNotFound", "person": person}

        if repay_match:
            verb = re.sub(r"\s+", " ", repay_match.group("verb").casefold())
            person = (repay_match.group("person") or "").strip() or None
            active_loans = self.list_active_loans()
            person_matches_loan = person and any(
                loan.get("person", "").casefold() == person.casefold()
                and loan.get("type") == "borrowed"
                for loan in active_loans
            )
            explicit_repayment = verb != "paid" or bool(
                re.search(r"\bloan\b", message, re.IGNORECASE)
            )
            if explicit_repayment or (verb == "paid" and person_matches_loan):
                amount = parse_amount(repay_match.group("amount"))
                if amount is None:
                    return invalid_amount(repay_match.group("amount"))
                repayment = self.repay_loan(
                    person=person,
                    amount=amount,
                    loan_type="borrowed",
                )
                if repayment:
                    return {
                        "type": "LoanRepaid",
                        "person": repayment["loan"]["person"],
                        "paid_amount": repayment["paid_amount"],
                        "amount_left": repayment["amount_left"],
                        "wallet_balance": repayment["wallet_balance"],
                        "synced_to_sheet": repayment["synced_to_sheet"],
                    }
                if active_loans:
                    return {
                        "type": "LoanRepaymentAmbiguous" if not person else "LoanRepaymentNotFound",
                        "person": person,
                    }
                return {"type": "LoanRepaymentNotFound", "person": person}

        borrow_match = re.search(
            rf"\b(?:borrowed|borrow|got\s+loan|took\s+loan|loan)\s*"
            rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})\s*(?:from|by)?\s*"
            rf"(?P<person>[A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*)?)",
            message,
            re.IGNORECASE,
        )
        if not borrow_match:
            borrow_match = re.search(
                rf"\b(?P<person>[A-Za-z][A-Za-z.'-]*)\s+se\s*"
                rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})\s+(?:udhaar|loan)\s+(?:lia|liya)\b",
                message,
                re.IGNORECASE,
            )
        if borrow_match:
            amount = parse_amount(borrow_match.group("amount"))
            if amount is None:
                return invalid_amount(borrow_match.group("amount"))
            loan = self.add_loan(
                person=borrow_match.group("person").strip(),
                amount=amount,
                loan_type="borrowed",
            )
            return {
                "type": "LoanBorrowed",
                "id": loan["id"],
                "person": loan["person"],
                "amount": loan["amount"],
                "wallet_balance": self.get_wallet_balance(),
            }

        lend_match = re.search(
            rf"\b(?:gave|lent)\s*(?:rs\.?|pkr)?\s*(?P<amount>{number})\s*"
            rf"(?:loan\s+to|to|ko)?\s*(?P<person>[A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*)?)",
            message,
            re.IGNORECASE,
        )
        if not lend_match:
            lend_match = re.search(
                rf"\b(?P<person>[A-Za-z][A-Za-z.'-]*)\s+ko\s*"
                rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})\s+(?:udhaar|loan)\s+(?:dia|diya)\b",
                message,
                re.IGNORECASE,
            )
        if lend_match:
            amount = parse_amount(lend_match.group("amount"))
            if amount is None:
                return invalid_amount(lend_match.group("amount"))
            loan = self.add_loan(
                person=lend_match.group("person").strip(),
                amount=amount,
                loan_type="lent",
            )
            return {
                "type": "LoanLent",
                "id": loan["id"],
                "person": loan["person"],
                "amount": loan["amount"],
                "wallet_balance": self.get_wallet_balance(),
            }

        one_off_match = re.match(
            r"^\s*(?:add|record|track|log)\s+(?P<details>.+)$",
            message,
            re.IGNORECASE,
        )
        if one_off_match and re.search(
            r"\b(?:due\s+payment|payment\s+due|have\s+to\s+pay|owe)\b",
            one_off_match.group("details"),
            re.IGNORECASE,
        ):
            details = one_off_match.group("details").strip()
            amount_match = re.search(rf"(?<!\w)(?P<amount>{number})(?!\w)", details)
            if not amount_match:
                return {"type": "DuePaymentNeedsAmount"}
            amount = parse_amount(amount_match.group("amount"))
            if amount is None:
                return invalid_amount(amount_match.group("amount"))

            title = details[:amount_match.start()].strip(" :-,")
            if not title:
                after_amount = details[amount_match.end():]
                title = re.split(
                    r"\b(?:due\s+payment|payment\s+due|which\s+i|that\s+i|before|by|due\s+on)\b",
                    after_amount,
                    maxsplit=1,
                    flags=re.IGNORECASE,
                )[0].strip(" :-,")
            title = re.sub(r"^(?:a|the)\s+", "", title, flags=re.IGNORECASE)
            title = re.sub(r"\s+(?:of|for)$", "", title, flags=re.IGNORECASE)
            if not title:
                return {"type": "DuePaymentNeedsTitle"}

            due_match = re.search(
                r"\b(?:before|by|due(?:\s+on)?)\s+(.+)$",
                details,
                re.IGNORECASE,
            )
            due_text = due_match.group(1).strip(" .!?") if due_match else None
            try:
                payment = self.add_due_payment(title, amount, due_text)
            except ValueError as exc:
                if "already passed" in str(exc) or "calendar date" in str(exc):
                    return {"type": "DuePaymentNeedsDateClarification", "reason": str(exc)}
                raise
            return {
                "type": "DuePayment",
                "id": payment["id"],
                "title": payment["title"],
                "amount": payment["amount"],
                "due_date": payment["due_date"],
                "due_date_text": payment["due_date_text"],
            }

        add_cash_match = re.search(
            rf"^\s*(?:add|added|deposit|deposited|got|received)\s*"
            rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})\s*"
            rf"(?:(?:in balance|to wallet|cash|in cash|pocket money|allowance))?"
            rf"(?:\s+(?:for|as|from|on)\s+(?P<note>.*?))?"
            rf"(?:\s+(?P<time>today|yesterday|tonight))?\s*$",
            message,
            re.IGNORECASE,
        )
        if add_cash_match:
            amount = parse_amount(add_cash_match.group("amount"))
            if amount is None:
                return invalid_amount(add_cash_match.group("amount"))
            note = (add_cash_match.group("note") or "Cash added to wallet").strip()
            transaction = self.add_transaction(
                amount=amount,
                category="Income / Allowance",
                description=note,
                type="Income",
            )
            return {
                "type": "CashAdded",
                "amount": amount,
                "description": note,
                "wallet_balance": self.get_wallet_balance(),
                "synced_to_sheet": transaction.get("synced_to_sheet", False),
            }

        wallet_add_match = re.search(
            rf"\b(?:update|increase|add)\s+(?:my\s+)?(?:wallet|cash|balance)\s+(?:by\s+)?"
            rf"(?:rs\.?|pkr)?\s*\+?(?P<amount>{number})\s*\+?\b",
            message,
            re.IGNORECASE,
        )
        if wallet_add_match:
            amount = parse_amount(wallet_add_match.group("amount"))
            if amount is None:
                return invalid_amount(wallet_add_match.group("amount"))
            transaction = self.add_transaction(
                amount=amount,
                category="Income / Allowance",
                description="Cash added to wallet",
                type="Income",
            )
            return {
                "type": "CashAdded",
                "amount": amount,
                "description": transaction["description"],
                "wallet_balance": self.get_wallet_balance(),
                "synced_to_sheet": transaction.get("synced_to_sheet", False),
            }

        is_recurring_creation = (
            re.search(r"\b(?:add|create|register|schedule|set\s+up)\b", message, re.IGNORECASE)
            and re.search(r"\b(?:recurring|monthly)\b", message, re.IGNORECASE)
        )
        if is_recurring_creation:
            recurring_match = re.search(
                rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})",
                message,
                re.IGNORECASE,
            )
        else:
            recurring_match = None
        if recurring_match:
            amount = parse_amount(recurring_match.group("amount"))
            if amount is None:
                return invalid_amount(recurring_match.group("amount"))
            due_day_match = re.search(
                r"\b(?:on|due(?:\s+on)?|day)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\b",
                message,
                re.IGNORECASE,
            )
            due_day = int(due_day_match.group(1)) if due_day_match else 1
            title_prefix = message[:recurring_match.start()].strip()
            title_suffix = message[recurring_match.end():].strip()
            title = title_prefix or title_suffix
            title = re.sub(
                r"^(?:add|create|register|schedule|set\s+up)\s+"
                r"(?:(?:a|the)\s+)?(?:recurring|monthly)\s*",
                "",
                title,
                flags=re.IGNORECASE,
            )
            title = re.sub(
                r"\b(?:on|due(?:\s+on)?|day)\s+(?:the\s+)?\d{1,2}"
                r"(?:st|nd|rd|th)?\b.*$",
                "",
                title,
                flags=re.IGNORECASE,
            ).strip(" :-,")
            if not title:
                return {"type": "RecurringNeedsTitle"}
            if not 1 <= due_day <= 31:
                return {"type": "InvalidRecurringDueDay", "due_day": due_day}
            bill = self.add_recurring_bill(title=title, amount=amount, due_day=due_day)
            return {
                "type": "Recurring",
                "title": bill["title"],
                "amount": bill["amount"],
                "due_day": bill["due_day"],
            }

        expense_patterns = [
            rf"\b(?:i\s+)?(?:spent|kharcha|bought|buy|used)\s*"
            rf"(?:rs\.?|pkr)?\s*(?P<amount>{number})"
            rf"(?:\s+(?:on|for|in)\s+|\s+)(?P<description>[^\n]{{2,100}})",
            rf"\bpaid\s*(?:rs\.?|pkr)?\s*(?P<amount>{number})\s+"
            rf"(?:on|for)\s+(?P<description>[^\n]{{2,100}})",
            rf"(?P<amount>{number})\s*(?:rs\.?|pkr|rupees)\s*"
            rf"(?:spent\s+on|for|kharcha)\s+(?P<description>[^\n]{{2,100}})",
            rf"\b(?:expense|kharcha)\s*:\s*(?P<amount>{number})\s+"
            rf"(?P<description>[^\n]{{2,100}})",
        ]
        for pattern in expense_patterns:
            match = re.search(pattern, message, re.IGNORECASE)
            if not match:
                continue
            amount = parse_amount(match.group("amount"))
            if amount is None:
                return invalid_amount(match.group("amount"))
            description = match.group("description").strip().rstrip(" .!?")
            description = re.sub(r"^(on|for|in)\s+", "", description, flags=re.IGNORECASE)
            if not description:
                continue
            transaction = self.add_transaction(
                amount=amount,
                description=description,
                type="Expense",
            )
            return {
                "type": "Expense",
                "amount": amount,
                "description": description,
                "category": transaction.get("category", "General"),
                "wallet_balance": self.get_wallet_balance(),
                "synced_to_sheet": transaction.get("synced_to_sheet", False),
            }

        return None

expense_service = ExpenseService()
