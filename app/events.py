from sqlalchemy.orm import Session

from app.models import OrderEvent


def log_event(db: Session, order_id: str, type_: str, **data) -> None:
    db.add(OrderEvent(order_id=order_id, type=type_, data=data or None))
