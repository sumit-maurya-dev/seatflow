# SeatFlow

An event-ticket booking backend built with Python and FastAPI. Currently it
provides a health endpoint only. Accounts, PostgreSQL, and booking are not
implemented yet. All current functionality runs locally without paid services.

## Setup

Use Python 3.13. From the project directory, in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000/docs> for the interactive API documentation.
`GET http://127.0.0.1:8000/health` returns HTTP 200 with `{"status":"ok"}`.
This checks that the app responds; it does not check a database or other services.
Stop the server with Ctrl+C.

On macOS or Linux, use `python3` to create the environment and
`.venv/bin/python` to run pip, Uvicorn, and pytest.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The health test sends an HTTP request through FastAPI's test client and checks
the response status, content type, and JSON body. It needs no running server or
database.
