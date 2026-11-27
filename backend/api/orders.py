from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import repo
from backend.api.deps import current_user, hospital_scope
from backend.services import orders as svc
from backend.whatsapp import effective_provider_name

router = APIRouter(prefix="/orders", tags=["orders"])


class CreateOrder(BaseModel):
    hospital_id: str
    drug_id: str
    quantity: int = Field(gt=0, le=1_000_000)
    reason: str = Field(default="", max_length=500)
    mode: Literal["autonomous", "oversight", "manual"] = "manual"
    phone_number: str | None = Field(default=None, max_length=20)


class Decision(BaseModel):
    approved: bool
    notes: str | None = Field(default=None, max_length=300)


@router.get("/hospital/{hospital_id}")
def list_orders(hospital_id: str, _: dict = Depends(hospital_scope)):
    orders = repo.list_orders(hospital_id)
    return {"hospital_id": hospital_id, "orders": orders, "total": len(orders)}


@router.post("/create")
def create(req: CreateOrder, user: dict = Depends(current_user)):
    if user.get("role") != "admin" and user.get("hid") != req.hospital_id:
        raise HTTPException(403, "You do not have access to this hospital")
    drug = repo.get_drug(req.drug_id)                       # price and name come from the DB, never from the client
    if drug is None:
        raise HTTPException(404, "Unknown drug")
    if req.mode == "oversight":
        if not req.phone_number:
            raise HTTPException(400, "A WhatsApp number is required for oversight mode")
        if effective_provider_name() != "mock" and not svc.phone_allowed(req.phone_number):
            raise HTTPException(400, "This number is not on the WhatsApp allow-list for this deployment")
    order = svc.create_order(hospital_id=req.hospital_id, drug_id=req.drug_id, drug_name=drug["name"], quantity=req.quantity,
                             unit_cost_inr=drug["price_inr"], reason=req.reason, mode=req.mode, phone_number=req.phone_number,
                             created_by=user["sub"])
    return {"success": True, "order_id": order["id"], "status": order["status"], "message": order["note"], "order": order}


@router.patch("/{order_id}/approve")
def decide(order_id: str, req: Decision, user: dict = Depends(current_user)):
    order = repo.get_order(order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    if user.get("role") != "admin" and user.get("hid") != order["hospital_id"]:
        raise HTTPException(403, "You do not have access to this order")
    status = "APPROVED" if req.approved else "REJECTED"
    note = req.notes or f"{'Approved' if req.approved else 'Rejected'} by pharmacist on the dashboard."
    if not repo.set_order_status(order_id, status, note, only_from=("DRAFT", "PENDING_APPROVAL")):
        raise HTTPException(409, f"Order is already {order['status'].replace('_', ' ').lower()}")
    return {"success": True, "order_id": order_id, "status": status}
