from fastapi import FastAPI

app = FastAPI(title="SeatFlow")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
