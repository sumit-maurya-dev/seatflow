from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.accounts import router
from app.bookings import router as bookings_router
from app.checkout import router as checkout_router
from app.config import jwt_secret
from app.events import router as events_router
from app.seats import router as seats_router
from app.holds import router as holds_router
from app.payments import router as payments_router


@asynccontextmanager
async def lifespan(app):
    jwt_secret()
    yield


app = FastAPI(title="SeatFlow", lifespan=lifespan)
app.include_router(router)
app.include_router(bookings_router)
app.include_router(events_router)
app.include_router(seats_router)
app.include_router(holds_router)
app.include_router(checkout_router)
app.include_router(payments_router)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    # Validation responses must not echo passwords or other submitted values.
    details = [{key: item[key] for key in ("loc", "msg", "type")} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
