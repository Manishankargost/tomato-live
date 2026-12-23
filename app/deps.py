import time
from dataclasses import dataclass

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.errors import AppError
from app.models import User
from app.security import decode_token

bearer = HTTPBearer(auto_error=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@dataclass(frozen=True)
class AuthUser:
    """Small read-only copy of the logged in user, cached to save a DB query per request."""
    id: str
    role: str
    name: str
    email: str | None
    lat: float | None
    lng: float | None


_CACHE: dict[str, tuple[float, AuthUser]] = {}
_CACHE_SECONDS = 300


def user_from_token(token: str, db: Session) -> AuthUser:
    try:
        data = decode_token(token)
    except jwt.PyJWTError:
        raise AppError(401, "unauthorized", "Invalid or expired token")
    uid = data["sub"]
    hit = _CACHE.get(uid)
    if hit is not None and time.monotonic() - hit[0] < _CACHE_SECONDS:
        return hit[1]
    user = db.get(User, uid)
    if user is None:
        raise AppError(401, "unauthorized", "User not found")
    cached = AuthUser(user.id, user.role, user.name, user.email, user.lat, user.lng)
    if len(_CACHE) > 50000:
        _CACHE.clear()
    _CACHE[uid] = (time.monotonic(), cached)
    return cached


def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> AuthUser:
    if creds is None:
        raise AppError(401, "unauthorized", "Missing bearer token")
    return user_from_token(creds.credentials, db)


def require_roles(*roles: str):
    def checker(user: AuthUser = Depends(current_user)) -> AuthUser:
        if user.role not in roles:
            raise AppError(403, "forbidden", "Your role cannot do this")
        return user

    return checker
