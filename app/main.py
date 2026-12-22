from fastapi import FastAPI

from app.errors import install_error_handlers
from app.routers import auth

app = FastAPI(title="Tomato Live")
install_error_handlers(app)
app.include_router(auth.router)


@app.get("/health")
def health():
    return {"status": "ok"}
