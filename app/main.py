import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.bootstrap import init_db
from app.config import settings
from app.dispatch import worker_loop
from app.errors import install_error_handlers
from app.routers import auth, orders, payments, riders, support, tracking

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    stop = threading.Event()
    if settings.run_worker:
        threading.Thread(target=worker_loop, args=(stop,), daemon=True, name="dispatch").start()
    yield
    stop.set()


app = FastAPI(
    title="Tomato Live",
    description="Order dispatch and live tracking backend",
    lifespan=lifespan,
)
install_error_handlers(app)

app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(tracking.router)
app.include_router(payments.router)
app.include_router(riders.router)
app.include_router(support.router)

if settings.enable_eval:
    from app.routers import eval_hooks

    app.include_router(eval_hooks.router)


@app.get("/health", tags=["default"])
def health():
    return {"status": "ok"}


@app.get('/', include_in_schema=False)
def home():
    from fastapi.responses import RedirectResponse
    return RedirectResponse('/docs')
