from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from typing import Optional
from app.services.expense_service import expense_service

router = APIRouter(prefix="/api/expense", tags=["Expenses"])

class TransactionPayload(BaseModel):
    amount: float = Field(gt=0, allow_inf_nan=False)
    category: Optional[str] = Field(default=None, max_length=80)
    description: str = Field(min_length=1, max_length=200)
    type: str = Field(default="Expense", min_length=1, max_length=20)
    date: Optional[str] = None

class ExpenseConfigPayload(BaseModel):
    google_sheet_webhook: Optional[str] = None
    currency: Optional[str] = Field(default=None, min_length=1, max_length=8)
    monthly_budget: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    auto_sync: Optional[bool] = None

@router.get("/transactions")
async def get_transactions(limit: int = Query(default=50, ge=1, le=500)):
    return expense_service.get_transactions(limit=limit)

@router.get("/summary")
async def get_summary():
    return expense_service.get_summary()

@router.post("/add")
async def add_transaction(payload: TransactionPayload):
    try:
        tx = expense_service.add_transaction(
            amount=payload.amount,
            category=payload.category,
            description=payload.description,
            type=payload.type,
            date=payload.date
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"success": True, "transaction": tx}

@router.delete("/{tx_id}")
async def delete_transaction(tx_id: int):
    try:
        success = expense_service.delete_transaction(tx_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not success:
        raise HTTPException(status_code=404, detail="Transaction not found")
    return {"success": True}

@router.get("/config")
async def get_config():
    return expense_service.get_config()

@router.post("/config")
async def update_config(payload: ExpenseConfigPayload):
    try:
        updated = expense_service.update_config(
            google_sheet_webhook=payload.google_sheet_webhook,
            currency=payload.currency,
            monthly_budget=payload.monthly_budget,
            auto_sync=payload.auto_sync
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"success": True, "config": updated}
