from sqlalchemy import select, text

from app.config import settings
from app.db import Base, SessionLocal, engine
from app.models import User
from app.security import hash_password


def init_db() -> None:
    import app.models  # noqa: F401  (registers tables)

    with engine.begin() as conn:
        # only one process at a time may create or alter tables
        conn.execute(text("SELECT pg_advisory_xact_lock(727272)"))
        Base.metadata.create_all(conn)
        conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen timestamptz"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_rider_loc ON users (role, last_seen)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_orders_rider_status ON orders (rider_id, status)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_offers_rider_status ON offers (rider_id, status)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_offers_order ON offers (order_id)"))
    ensure_admin()


def ensure_admin() -> None:
    if not (settings.admin_email and settings.admin_password):
        return
    db = SessionLocal()
    try:
        if db.scalar(select(User).where(User.email == settings.admin_email)) is None:
            db.add(
                User(
                    role="admin",
                    name="Admin",
                    email=settings.admin_email,
                    password_hash=hash_password(settings.admin_password),
                )
            )
            try:
                db.commit()
            except Exception:
                db.rollback()
    finally:
        db.close()
