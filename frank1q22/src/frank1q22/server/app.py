from contextlib import asynccontextmanager
import hmac
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from frank1q22 import __version__
from frank1q22.server import db
from frank1q22.server.routers import events, export, hints, intents, projects, settings

STATIC_DIR = Path(__file__).parent / "static"

# Marketing landing page lives at the repo root (site/index.html) and is the
# public home page. It ships with the source checkout; when the app is run from
# an installed wheel without the repo, this path simply won't exist and `/`
# gracefully falls back to the product UI.
_LANDING_FILE = Path(__file__).resolve().parents[4] / "site" / "index.html"

# Paths reachable without an API token even when one is configured: the landing
# page, the product UI shell, its assets, the health probe, and the favicon.
# Every other route is a protected API endpoint.
_AUTH_EXEMPT_EXACT = {"/", "/app", "/health", "/favicon.svg", "/favicon.ico"}
_AUTH_EXEMPT_PREFIXES = ("/static/",)


def _configured_api_token() -> str:
    return (os.environ.get("FRANK1Q22_API_TOKEN") or "").strip()


def _extract_request_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    header_token = (request.headers.get("x-api-token") or "").strip()
    if header_token:
        return header_token
    # EventSource cannot set headers, so the SSE stream falls back to a query
    # token. Kept as a documented fallback only; prefer the header elsewhere.
    return (request.query_params.get("token") or "").strip()


class ApiTokenMiddleware(BaseHTTPMiddleware):
    """Require a shared token on API routes when FRANK1Q22_API_TOKEN is set.

    Opt-in and backward compatible: with no token configured (the default,
    and the norm for a 127.0.0.1 bind) every request passes untouched. When a
    token is set — the intended posture for 0.0.0.0 / container exposure — API
    routes demand a matching Bearer/X-API-Token header, while the UI shell,
    static assets, and /health stay open so the page can still load and the
    user can enter the token.
    """

    async def dispatch(self, request: Request, call_next):
        token = _configured_api_token()
        if token and request.method != "OPTIONS":
            # OPTIONS is a CORS preflight and carries no credentials by design;
            # blocking it here would break cross-origin API calls when both a
            # token and CORS are configured. The real request that follows is
            # still checked.
            path = request.url.path
            exempt = path in _AUTH_EXEMPT_EXACT or path.startswith(_AUTH_EXEMPT_PREFIXES)
            if not exempt and not hmac.compare_digest(_extract_request_token(request), token):
                return JSONResponse({"detail": "Invalid or missing API token"}, status_code=401)
        return await call_next(request)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.configure(db.DEFAULT_DB)
    yield


app = FastAPI(
    title="CyberCTF Agent",
    description="CTF solving agent powered by a fact-graph exploration protocol",
    version=__version__,
    lifespan=lifespan,
)

# Starlette runs the last-added middleware outermost. Add the token gate first
# and CORS second so CORS ends up on the outside and can attach headers even to
# the 401 the token gate may return.
app.add_middleware(ApiTokenMiddleware)

# CORS is off by default (same-origin only, the secure default for a local UI).
# Set FRANK1Q22_CORS_ORIGINS to a comma-separated allowlist to opt in.
_cors_origins = [o.strip() for o in (os.environ.get("FRANK1Q22_CORS_ORIGINS") or "").split(",") if o.strip()]
if _cors_origins:
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(settings.router)
app.include_router(projects.router)
app.include_router(hints.router)
app.include_router(intents.router)
app.include_router(export.router)
app.include_router(events.router)


@app.get("/health", include_in_schema=False)
def health():
    # Liveness + a cheap DB round-trip so orchestrators can distinguish "process
    # up" from "database reachable".
    try:
        with db.get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as exc:  # noqa: BLE001 - report any DB failure as unhealthy
        return JSONResponse({"status": "unhealthy", "detail": str(exc)}, status_code=503)
    return {"status": "ok", "version": __version__}


_NO_STORE = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/", include_in_schema=False)
def index():
    # Public home: the marketing landing page, which links into the product
    # console at /app. Falls back to the product UI when the landing file is
    # absent (e.g. running from an installed wheel without the repo checkout).
    if _LANDING_FILE.is_file():
        return FileResponse(_LANDING_FILE, headers=_NO_STORE)
    return FileResponse(STATIC_DIR / "index.html", headers=_NO_STORE)


@app.get("/app", include_in_schema=False)
def app_console():
    # The live product UI (fact-graph console).
    return FileResponse(STATIC_DIR / "index.html", headers=_NO_STORE)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
