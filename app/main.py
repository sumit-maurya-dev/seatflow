from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.accounts import router

app = FastAPI(title="SeatFlow")
app.include_router(router)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    # Validation responses must not echo passwords or other submitted values.
    details = [{key: item[key] for key in ("loc", "msg", "type")} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
