warning: in the working copy of 'app/main.py', LF will be replaced by CRLF the next time Git touches it
warning: in the working copy of 'app/models.py', LF will be replaced by CRLF the next time Git touches it
[1mdiff --git a/app/main.py b/app/main.py[m
[1mindex 612043a..ea5d6e3 100644[m
[1m--- a/app/main.py[m
[1m+++ b/app/main.py[m
[36m@@ -1,16 +1,19 @@[m
[31m-from fastapi import FastAPI[m
[32m+[m[32m﻿from fastapi import FastAPI[m
 [m
 from app.config import settings[m
 from app.errors import install_error_handlers[m
[31m-from app.routers import auth[m
[32m+[m[32mfrom app.routers import auth, orders, payments, riders[m
 [m
 app = FastAPI(title="Tomato Live")[m
 install_error_handlers(app)[m
[32m+[m
 app.include_router(auth.router)[m
[32m+[m[32mapp.include_router(orders.router)[m
[32m+[m[32mapp.include_router(payments.router)[m
[32m+[m[32mapp.include_router(riders.router)[m
 [m
 if settings.enable_eval:[m
     from app.routers import eval_hooks[m
[31m-[m
     app.include_router(eval_hooks.router)[m
 [m
 [m
[1mdiff --git a/app/models.py b/app/models.py[m
[1mindex 77670aa..21ad7e4 100644[m
[1m--- a/app/models.py[m
[1m+++ b/app/models.py[m
[36m@@ -1,4 +1,4 @@[m
[31m-import uuid[m
[32m+[m[32m﻿import uuid[m
 from datetime import datetime, timezone[m
 from sqlalchemy import String, Integer, Numeric, Float, Boolean, DateTime, ForeignKey, Index, text[m
 from sqlalchemy.orm import Mapped, mapped_column[m
[36m@@ -22,6 +22,7 @@[m [mclass User(Base):[m
     password_hash: Mapped[str | None] = mapped_column(String(200), nullable=True)[m
     lat: Mapped[float | None] = mapped_column(Float, nullable=True)[m
     lng: Mapped[float | None] = mapped_column(Float, nullable=True)[m
[32m+[m[32m    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)[m
     capacity: Mapped[int] = mapped_column(Integer, default=2)[m
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)[m
 [m
[36m@@ -66,3 +67,4 @@[m [mclass PaymentEvent(Base):[m
     id: Mapped[str] = mapped_column(String(100), primary_key=True)[m
     order_id: Mapped[str] = mapped_column(String(32))[m
     received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)[m
[41m+[m
