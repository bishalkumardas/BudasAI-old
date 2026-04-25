import time
import os
import sys
import uvicorn
import traceback
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

print("[MAIN] Starting application initialization...")
print(f"[MAIN] Python: {sys.version}")
print("[MAIN] FastAPI: importing...")

# Import routers with error handling
try:
    print("[MAIN] Importing routes.pages...")
    from routes.pages import router as pages_router
    print("[OK] routes.pages imported successfully")
except Exception as e:
    print(f"[ERROR] Failed to import routes.pages: {e}")
    traceback.print_exc()
    sys.exit(1)

try:
    print("[MAIN] Importing admin_routes...")
    from admin_routes import router as admin_router
    print("[OK] admin_routes imported successfully")
except Exception as e:
    print(f"[ERROR] Failed to import admin_routes: {e}")
    traceback.print_exc()
    sys.exit(1)

try:
    print("[MAIN] Importing routes.client_requests...")
    from routes.client_requests import router as client_requests_router
    print("[OK] routes.client_requests imported successfully")
except Exception as e:
    print(f"[ERROR] Failed to import routes.client_requests: {e}")
    traceback.print_exc()
    sys.exit(1)

try:
    print("[MAIN] Importing routes.admin_service...")
    from routes.admin_service import router as admin_service_router
    print("[OK] routes.admin_service imported successfully")
except Exception as e:
    print(f"[ERROR] Failed to import routes.admin_service: {e}")
    traceback.print_exc()
    sys.exit(1)

print("[MAIN] Creating FastAPI app...")

# Startup and shutdown events
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    print("\n" + "="*60)
    print("[STARTUP] Starting BudasAI application...")
    print("="*60)
    
    try:
        print(f"[STARTUP] Environment: {'Railway' if os.getenv('RAILWAY_ENVIRONMENT') else 'Local'}")
        
        # Test currency loading
        try:
            print("[STARTUP] Loading currency rates...")
            from utils.currency import load_currency_rates
            rates = await load_currency_rates()
            print(f"[OK] Currency rates loaded: {list(rates.keys())}")
        except Exception as e:
            print(f"[WARN] Currency loading failed (will use defaults): {e}")
        
        print("[OK] Startup complete. Application ready to accept requests.")
        print("="*60 + "\n")
    except Exception as e:
        print(f"[ERROR] STARTUP FAILED: {e}")
        traceback.print_exc()
        raise
    
    yield
    
    # Shutdown
    print("\n" + "="*60)
    print("[SHUTDOWN] Shutting down BudasAI application...")
    print("="*60)

print("[MAIN] Creating app with lifespan...")
app = FastAPI(lifespan=lifespan)
_error_templates = Jinja2Templates(directory="templates")
REQUEST_LOG_ENABLED = os.getenv("ENABLE_REQUEST_LOGS", "false").strip().lower() == "true"
EXPOSE_ERROR_DETAILS = os.getenv("EXPOSE_ERROR_DETAILS", "false").strip().lower() == "true"


def _parse_csv_env(name: str, default: str) -> list[str]:
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


@app.middleware("http")
async def debug_middleware(request: Request, call_next):
    if not REQUEST_LOG_ENABLED:
        return await call_next(request)

    request_id = id(request)
    start_time = time.time()

    print(f"\n{'='*70}")
    print(f"[REQUEST] #{request_id}")
    print(f"Method: {request.method}")
    print(f"Path: {request.url.path}")
    print(f"{'='*70}")

    try:
        response = await call_next(request)
        process_time = time.time() - start_time

        print(f"\n[RESPONSE] #{request_id}")
        print(f"Status: {response.status_code}")
        print(f"Time: {process_time:.3f}s")
        print(f"{'='*70}\n")

        return response

    except Exception as e:
        print(f"[ERROR] Request #{request_id}: {e}")
        raise


# ── Error page renderer ────────────────────────────────────────────────────────
_HTTP_ERROR_MESSAGES = {
    400: ("Bad Request",        "The request could not be understood by the server."),
    403: ("Access Denied",      "You don't have permission to view this page. Please make sure you're logged in with the right account."),
    404: ("Page Not Found",     "The page you're looking for doesn't exist or may have been moved."),
    405: ("Method Not Allowed", "This action is not allowed on this URL."),
    422: ("Validation Error",   "The submitted data was invalid. Please check your input and try again."),
    500: ("Server Error",       "Something went wrong on our end. Please try again in a moment."),
}

async def _render_error_page(request: Request, exc) -> HTMLResponse:
    """Render error.html for any HTTP error. Falls back to JSON on template failure."""
    # Let redirects pass through untouched
    status_code = getattr(exc, "status_code", 500)
    if status_code in (301, 302, 303, 307, 308):
        from fastapi.responses import RedirectResponse
        loc = getattr(exc, "headers", {}).get("Location", "/") if hasattr(exc, "headers") else "/"
        return RedirectResponse(url=loc, status_code=status_code)
    title, default_msg = _HTTP_ERROR_MESSAGES.get(status_code, ("Error", "An unexpected error occurred."))
    raw_detail = getattr(exc, "detail", None)
    message = raw_detail if raw_detail and raw_detail != title else default_msg
    try:
        return _error_templates.TemplateResponse(
            "error.html",
            {"request": request, "code": status_code, "title": title, "message": message},
            status_code=status_code,
        )
    except Exception:
        return JSONResponse(status_code=status_code, content={"detail": str(message)})


# Register by exception CLASS (catches raise HTTPException(...) in route handlers)
@app.exception_handler(HTTPException)
async def _http_exc_class_handler(request: Request, exc: HTTPException):
    return await _render_error_page(request, exc)

# Register by STATUS CODE (catches Starlette's routing 404/405 and any other HTTP error)
for _code in (400, 403, 404, 405, 422, 500):
    app.add_exception_handler(_code, _render_error_page)


# Global exception handler (unhandled Python exceptions → 500 error page)
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    error_id = id(exc)
    print(f"\n{'='*70}")
    print(f"[EXCEPTION] #{error_id}")
    print(f"{'='*70}")
    print(f"Method: {request.method}")
    print(f"Path: {request.url.path}")
    print(f"Exception Type: {type(exc).__name__}")
    print(f"Exception: {exc}")
    traceback.print_exc()
    print(f"{'='*70}\n")

    class _FakeHTTPExc:
        status_code = 500
        detail = None
        headers = {}

    return await _render_error_page(request, _FakeHTTPExc())

@app.get("/ads.txt")
async def ads():
    return FileResponse("ads.txt", media_type="text/plain")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)

# CORS middleware
print("[MAIN] Adding CORS middleware...")
cors_origins = _parse_csv_env("CORS_ALLOW_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000")
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"]
)

# Trusted hosts middleware
print("[MAIN] Adding TrustedHost middleware...")
enforce_trusted_hosts = os.getenv("ENFORCE_TRUSTED_HOSTS", "false").strip().lower() == "true"
if enforce_trusted_hosts:
    railway_domain = (os.getenv("RAILWAY_PUBLIC_DOMAIN") or "").strip()
    default_trusted_hosts = "localhost,127.0.0.1"
    if os.getenv("RAILWAY_ENVIRONMENT"):
        default_trusted_hosts = "localhost,127.0.0.1,.up.railway.app"

    trusted_hosts = _parse_csv_env("TRUSTED_HOSTS", default_trusted_hosts)
    if railway_domain and railway_domain not in trusted_hosts:
        trusted_hosts.append(railway_domain)
    print(f"[MAIN] TrustedHost enabled with: {trusted_hosts}")
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=trusted_hosts
    )
else:
    print("[MAIN] TrustedHost disabled (set ENFORCE_TRUSTED_HOSTS=true to enable)")

# Static files
print("[MAIN] Mounting static files...")
if os.path.isdir("static"):
    app.mount("/static", StaticFiles(directory="static"), name="static")
    print("[OK] Static files mounted")
else:
    print("[WARN] static/ directory not found")

# Routers
print("[MAIN] Including routers...")
try:
    app.include_router(pages_router)
    print("[OK] pages_router included")
except Exception as e:
    print(f"[ERROR] Failed to include pages_router: {e}")
    traceback.print_exc()

try:
    app.include_router(admin_router)
    print("[OK] admin_router included")
except Exception as e:
    print(f"[ERROR] Failed to include admin_router: {e}")
    traceback.print_exc()

try:
    app.include_router(client_requests_router)
    print("[OK] client_requests_router included")
except Exception as e:
    print(f"[ERROR] Failed to include client_requests_router: {e}")
    traceback.print_exc()

try:
    app.include_router(admin_service_router)
    print("[OK] admin_service_router included")
except Exception as e:
    print(f"[ERROR] Failed to include admin_service_router: {e}")
    traceback.print_exc()

print("\n[OK] Application initialization complete!")
print("[MAIN] Waiting for Uvicorn to start server...\n")

if __name__ == "__main__":
    # Use PORT env variable if set by Railway, otherwise default to 8000
    port = int(os.environ.get("PORT", 8000))
    print(f"[STARTUP] Starting Uvicorn server on http://0.0.0.0:{port}")
    uvicorn.run("main:app", host="0.0.0.0", port=port, log_level="info")