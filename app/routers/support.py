import json
import re

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.delay import TERMINAL, classify_delay, order_facts
from app.deps import get_db, require_roles
from app.errors import AppError
from app.models import Order, User

router = APIRouter(tags=["support"])


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    order_id: str | None = Field(default=None, max_length=32)


def find_order(db: Session, viewer: User, order_id: str | None) -> Order | None:
    """Only ever returns an order the viewer is allowed to see."""
    if order_id:
        order = db.get(Order, order_id)
        if order is None:
            return None
        if viewer.role != "admin" and order.customer_id != viewer.id:
            raise AppError(403, "forbidden", "This is not your order")
        return order
    if viewer.role == "customer":
        return db.scalar(
            select(Order)
            .where(Order.customer_id == viewer.id)
            .order_by(Order.created_at.desc())
            .limit(1)
        )
    return None


# ---- tools the model may call (also used by the rule-based fallback) ----

def tool_get_order_status(db, viewer, default_order_id, args):
    order = find_order(db, viewer, args.get("order_id") or default_order_id)
    if order is None:
        return {"error": "No matching order found for this user."}
    return order_facts(db, order)


def tool_get_delay_analysis(db, viewer, default_order_id, args):
    order = find_order(db, viewer, args.get("order_id") or default_order_id)
    if order is None:
        return {"error": "No matching order found for this user."}
    return classify_delay(db, order)


TOOLS = {
    "get_order_status": tool_get_order_status,
    "get_delay_analysis": tool_get_delay_analysis,
}

TOOL_SPECS = [
    {
        "name": "get_order_status",
        "description": "Get the real current status, rider, ETA and history of an order. "
        "If order_id is omitted the customer's most recent order is used.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": [],
        },
    },
    {
        "name": "get_delay_analysis",
        "description": "Get the classified reason why an order may be late.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": [],
        },
    },
]

SYSTEM = (
    "You are the customer support assistant for Tomato, a food delivery app. "
    "Always call a tool to get real order data before answering. "
    "State only facts returned by tools. Never guess or invent a status, rider, time or reason. "
    "If a tool says no order was found, say you cannot find the order. "
    "Answer in two or three short sentences."
)

STATUS_TEXT = {
    "PLACED": "placed and waiting for the restaurant",
    "ACCEPTED": "accepted by the restaurant and being prepared",
    "READY": "ready for pickup",
    "PICKED_UP": "picked up and on its way to you",
    "DELIVERED": "delivered",
    "CANCELLED": "cancelled",
}


def intent_of(question: str) -> str:
    q = question.lower()
    if re.search(r"\b(late|delay|delayed|slow|why|taking so long|long time|still not)\b", q):
        return "why_late"
    return "where_is_my_order"


def eta_text(facts: dict) -> str:
    eta = facts.get("eta_seconds")
    if eta is None or facts["status"] in TERMINAL:
        return ""
    minutes = max(1, round(eta / 60))
    return f" Estimated arrival in about {minutes} minute(s)."


def rule_answer(intent: str, facts: dict, delay: dict) -> str:
    status = facts["status"]
    base = f"Your order {facts['order_id']} is {STATUS_TEXT.get(status, status.lower())}."
    if intent == "where_is_my_order":
        extra = ""
        if facts["rider_assigned"] and status in ("READY", "PICKED_UP"):
            extra = " A rider is assigned."
            if facts["rider_online"] is False:
                extra += " The rider's location has not updated recently."
        return base + extra + eta_text(facts)
    if status in TERMINAL:
        return base
    if delay["delayed"]:
        return f"{base} It is running late: {delay['detail']}{eta_text(facts)}"
    return f"{base} It does not look delayed: {delay['detail']}{eta_text(facts)}"


def llm_answer(db, viewer, question, default_order_id):
    import anthropic

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=25.0)
    messages = [{"role": "user", "content": question}]
    gathered = {}
    for _ in range(4):
        resp = client.messages.create(
            model=settings.anthropic_model,
            max_tokens=400,
            system=SYSTEM,
            tools=TOOL_SPECS,
            messages=messages,
        )
        if resp.stop_reason != "tool_use":
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            if not gathered:
                raise RuntimeError("model answered without using a tool")
            return text, gathered
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type != "tool_use":
                continue
            fn = TOOLS.get(block.name)
            out = fn(db, viewer, default_order_id, block.input or {}) if fn else {"error": "unknown tool"}
            gathered[block.name] = out
            results.append(
                {"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(out)}
            )
        messages.append({"role": "user", "content": results})
    raise RuntimeError("too many tool rounds")


@router.post("/api/support/ask")
def ask(
    body: AskIn,
    user: User = Depends(require_roles("customer", "admin")),
    db: Session = Depends(get_db),
):
    order = find_order(db, user, body.order_id)
    if order is None:
        return {
            "answer": "I cannot find an order for you. Please check the order id.",
            "order_id": None,
            "intent": intent_of(body.question),
            "delay": None,
            "facts": None,
            "source": "rules",
        }

    intent = intent_of(body.question)
    facts = order_facts(db, order)
    delay = classify_delay(db, order)

    answer, source = None, "rules"
    if settings.anthropic_api_key:
        try:
            answer, gathered = llm_answer(db, user, body.question, order.id)
            source = "llm"
        except Exception:
            answer = None
    if answer is None:
        answer = rule_answer(intent, facts, delay)

    return {
        "answer": answer,
        "order_id": order.id,
        "intent": intent,
        "delay": {
            "reason": delay["reason"],
            "delayed": delay["delayed"],
            "detail": delay["detail"],
        },
        "facts": {
            "status": facts["status"],
            "paid": facts["paid"],
            "rider_assigned": facts["rider_assigned"],
            "eta_seconds": facts["eta_seconds"],
            "minutes_in_current_status": facts["minutes_in_current_status"],
        },
        "source": source,
    }


@router.get("/api/ops/delays", tags=["ops"])
def delay_report(
    user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
):
    orders = db.scalars(
        select(Order)
        .where(Order.status.notin_(TERMINAL))
        .order_by(Order.created_at)
        .limit(500)
    ).all()
    rows = [classify_delay(db, o) for o in orders]
    summary: dict[str, int] = {}
    for r in rows:
        if r["delayed"]:
            summary[r["reason"]] = summary.get(r["reason"], 0) + 1
    return {"delayed_by_reason": summary, "orders": rows}
