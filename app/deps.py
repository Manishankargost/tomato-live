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


def user_from_token(token: str, db: Session) -> User:
    try:
        data = decode_token(token)
    except jwt.PyJWTError:
        raise AppError(401, "unauthorized", "Invalid or expired token")
    user = db.get(User, data["sub"])
    if user is None:
        raise AppError(401, "unauthorized", "User not found")
    return user


def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    if creds is None:
        raise AppError(401, "unauthorized", "Missing bearer token")
    return user_from_token(creds.credentials, db)


def require_roles(*roles: str):
    def checker(user: User = Depends(current_user)) -> User:
        if user.role not in roles:
            raise AppError(403, "forbidden", "Your role cannot do this")
        return user

    return checker
