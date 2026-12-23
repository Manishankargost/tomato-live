"""Dispatch worker.

The HTTP request that marks an order READY only inserts a row into
dispatch_jobs. This background loop turns jobs into offers.

Safety rules (what the walkthrough will ask about):
  * one live offer per order: a partial unique index in Postgres
  * one rider per order: accept locks order -> rider -> offer rows
  * capacity: active orders + pending offers must stay below capacity,
    checked while the rider row is locked, both when offering and accepting
  * several workers can run at once: jobs are claimed with SKIP LOCKED
"""
import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import exists, func, select, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import SessionLocal
from app.events import log_event
from app.geo import haversine_km
from app.models import DispatchJob, Offer, Order, User, now

log = logging.getLogger("dispatch")

ACTIVE_STATUSES = ("READY", "PICKED_UP")
wake = threading.Event()


def enqueue(db, order_id: str) -> None:
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
    if job is None:
        db.add(DispatchJob(order_id=order_id))
    else:
        job.status = "PENDING"
    wake.set()


def finish_jobs(db, order_id: str) -> None:
    db.execute(
        update(DispatchJob)
        .where(DispatchJob.order_id == order_id)
        .values(status="DONE")
    )


def rider_load(db, rider_id: str) -> int:
    active = db.scalar(
        select(func.count())
        .select_from(Order)
        .where(Order.rider_id == rider_id, Order.status.in_(ACTIVE_STATUSES))
    )
    pending = db.scalar(
        select(func.count())
        .select_from(Offer)
        .where(
            Offer.rider_id == rider_id,
            Offer.status == "PENDING",
            Offer.expires_at > now(),
        )
    )
    return (active or 0) + (pending or 0)


def active_orders(db, rider_id: str) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(Order)
            .where(Order.rider_id == rider_id, Order.status.in_(ACTIVE_STATUSES))
        )
        or 0
    )


def pickup_point(db, order: Order) -> tuple[float, float]:
    restaurant = db.get(User, order.restaurant_id)
    if restaurant is not None and restaurant.lat is not None and restaurant.lng is not None:
        return restaurant.lat, restaurant.lng
    return order.drop_lat, order.drop_lng


def ranked_riders(db, order: Order, origin: tuple[float, float], only_untried: bool):
    cutoff = now() - timedelta(seconds=settings.rider_offline_seconds)
    radius = settings.dispatch_radius_km
    dlat = radius / 111.0
    dlng = radius / (111.0 * max(math.cos(math.radians(origin[0])), 0.01))
    query = select(User).where(
        User.role == "rider",
        User.last_seen > cutoff,
        User.lat.between(origin[0] - dlat, origin[0] + dlat),
        User.lng.between(origin[1] - dlng, origin[1] + dlng),
    )
    if only_untried:
        tried = select(Offer.rider_id).where(Offer.order_id == order.id)
        query = query.where(~User.id.in_(tried))
    scored = []
    for rider in db.scalars(query).all():
        d = haversine_km(origin[0], origin[1], rider.lat, rider.lng)
        if d <= radius:
            scored.append((d, rider))
    scored.sort(key=lambda x: x[0])
    return scored


def expire_offers() -> None:
    db = SessionLocal()
    try:
        rows = db.execute(
            update(Offer)
            .where(Offer.status == "PENDING", Offer.expires_at < now())
            .values(status="EXPIRED")
            .returning(Offer.id, Offer.order_id, Offer.rider_id)
        ).all()
        for row in rows:
            log_event(db, row.order_id, "offer_expired", rider_id=row.rider_id, offer_id=row.id)
        db.commit()
    except Exception:
        db.rollback()
        log.exception("expire_offers failed")
    finally:
        db.close()


def jobs_needing_work() -> list[str]:
    db = SessionLocal()
    try:
        live_offer = exists().where(
            Offer.order_id == DispatchJob.order_id,
            ((Offer.status == "PENDING") & (Offer.expires_at > now()))
            | (Offer.status == "ACCEPTED"),
        )
        # Jobs that are waiting on a live offer need no attention until it ends.
        rows = db.scalars(
            select(DispatchJob.id)
            .where(DispatchJob.status == "PENDING", ~live_offer)
            .order_by(DispatchJob.created_at)
            .limit(500)
        ).all()
        return list(rows)
    finally:
        db.close()


def process_job(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = db.scalar(
            select(DispatchJob)
            .where(DispatchJob.id == job_id, DispatchJob.status == "PENDING")
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return
        order = db.scalar(
            select(Order).where(Order.id == job.order_id).with_for_update()
        )
        if order is None or order.status != "READY" or order.rider_id:
            job.status = "DONE"
            db.commit()
            return

        live = db.scalar(
            select(Offer).where(
                Offer.order_id == order.id, Offer.status.in_(("PENDING", "ACCEPTED"))
            )
        )
        if live is not None:
            if live.status == "ACCEPTED":
                job.status = "DONE"
                db.commit()
                return
            if live.expires_at > now():
                db.rollback()
                return
            live.status = "EXPIRED"
            log_event(db, order.id, "offer_expired", rider_id=live.rider_id, offer_id=live.id)
            db.flush()

        origin = pickup_point(db, order)
        candidates = ranked_riders(db, order, origin, only_untried=True)
        if not candidates:
            # everyone nearby already had a turn: start a new round
            candidates = ranked_riders(db, order, origin, only_untried=False)

        for distance, rider in candidates:
            locked = db.scalar(
                select(User)
                .where(User.id == rider.id)
                .with_for_update(skip_locked=True)
            )
            if locked is None:
                continue  # another worker is busy with this rider
            if rider_load(db, locked.id) >= locked.capacity:
                continue
            offer = Offer(
                order_id=order.id,
                rider_id=locked.id,
                expires_at=now() + timedelta(seconds=settings.offer_ttl_seconds),
            )
            db.add(offer)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                return
            log_event(
                db, order.id, "offer_created",
                rider_id=locked.id, offer_id=offer.id, distance_km=round(distance, 3),
            )
            job.attempts += 1
            db.commit()
            return

        job.attempts += 1
        db.commit()
    except Exception:
        db.rollback()
        log.exception("process_job failed")
    finally:
        db.close()


def worker_loop(stop: threading.Event) -> None:
    log.info("dispatch worker started")
    pool = ThreadPoolExecutor(max_workers=4)
    while not stop.is_set():
        try:
            expire_offers()
            ids = jobs_needing_work()
            if ids:
                list(pool.map(process_job, ids))
        except Exception:
            log.exception("dispatch tick failed")
        wake.wait(1.0)
        wake.clear()
    pool.shutdown(wait=False)
