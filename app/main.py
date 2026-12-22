from fastapi import FastAPI

app = FastAPI(title="Tomato Live")


@app.get("/health")
def health():
    return {"status": "ok"}
