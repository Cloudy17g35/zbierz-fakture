"""Lokalny serwer HTTP: API dla przeglądarki i pliki interfejsu."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .service import InvoiceService, LoginError

STATIC_DIR = Path(__file__).parent / "static"


class LoginRequest(BaseModel):
    nip: str
    token: str | None = None
    env: str = "prod"
    remember: bool = True


class PaidRequest(BaseModel):
    paid: bool


class LogoutRequest(BaseModel):
    forget: bool = False


def create_app(service: InvoiceService, port: int, demo: bool = False) -> FastAPI:
    app = FastAPI(title="Zbierz fakturę", docs_url=None, redoc_url=None, openapi_url=None)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Chroni przed stronami z internetu, które próbowałyby rozmawiać z localhost
        # (DNS rebinding, CSRF): akceptujemy tylko własny adres i własne pochodzenie.
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"detail": "Niedozwolony adres."}, status_code=403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin not in allowed_origins:
                return JSONResponse({"detail": "Niedozwolone pochodzenie żądania."}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'"
        )
        return response

    @app.get("/api/status")
    def status():
        data = service.status()
        data["demo"] = demo
        return data

    @app.post("/api/login")
    def login(body: LoginRequest):
        try:
            service.login(body.nip, body.token, body.env, body.remember)
        except LoginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = service.sync()
        return {"ok": True, "message": result.message}

    @app.post("/api/auto-login")
    def auto_login():
        try:
            if not service.auto_login():
                return {"ok": False}
        except LoginError as exc:
            return {"ok": False, "message": str(exc)}
        result = service.sync()
        return {"ok": True, "message": result.message}

    @app.post("/api/logout")
    def logout(body: LogoutRequest):
        service.logout(forget=body.forget)
        return {"ok": True}

    @app.post("/api/sync")
    def sync():
        try:
            result = service.sync()
        except LoginError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"ok": True, "newInvoices": result.new_invoices, "message": result.message}

    @app.get("/api/invoices")
    def invoices(page: int = 1, filter: str = "unpaid"):
        try:
            return service.invoices(page=page, filter=filter)
        except LoginError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @app.post("/api/invoices/{ksef_number}/paid")
    def set_paid(ksef_number: str, body: PaidRequest):
        try:
            service.set_paid(ksef_number, body.paid)
        except LoginError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Nie ma takiej faktury.") from exc
        return {"ok": True}

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
