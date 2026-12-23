from fastapi import FastAPI

from app.config import settings
from app.errors import install_error_handlers
from app.routers import auth, orders

app = FastAPI(title="Tomato Live")
install_error_handlers(app)
app.include_router(auth.router)
app.include_router(orders.router)

if settings.enable_eval:
    from app.routers import eval_hooks

    app.include_router(eval_hooks.router)


@app.get("/health")
def health():
    return {"status": "ok"}
