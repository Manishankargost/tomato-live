from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import current_user, get_db
from app.errors import AppError
from app.models import User
from app.security import create_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(pattern=EMAIL)
    password: str = Field(min_length=6, max_length=100)
    role: Literal["customer", "restaurant", "rider"]


class LoginIn(BaseModel):
    email: str = Field(pattern=EMAIL)
    password: str = Field(min_length=1, max_length=100)


@router.post("/register", status_code=201)
def register(body: RegisterIn, db: Session = Depends(get_db)):
    exists = db.scalar(select(User).where(User.email == body.email))
    if exists:
        raise AppError(409, "conflict", "Email already registered")
    user = User(
        role=body.role,
        name=body.name,
        email=body.email,
        password_hash=hash_password(body.password),
    )
    db.add(user)
    db.commit()
    return {"id": user.id, "role": user.role, "token": create_token(user.id, user.role)}


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email))
    if user is None or not user.password_hash or not verify_password(body.password, user.password_hash):
        raise AppError(401, "unauthorized", "Wrong email or password")
    return {"id": user.id, "role": user.role, "token": create_token(user.id, user.role)}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return {"id": user.id, "role": user.role, "name": user.name, "email": user.email}
