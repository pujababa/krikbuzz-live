from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.auth import SESSION_COOKIE_NAME, get_optional_user
from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.models import User
from app.routers import admin as admin_router
from app.routers import auth as auth_router
from app.routers import fan as fan_router
from app.routers import lab as lab_router
from app.routers import matches as matches_router
from app.routers import ws as ws_router
from app.services.cricket import ensure_demo_seed
from app.services.simulator import start_simulator, stop_simulator
from app.services.ws_manager import ws_manager

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        ensure_demo_seed(db)
    finally:
        db.close()
    await ws_manager.start()
    settings = get_settings()
    if settings.auto_start_demo_simulator:
        start_simulator("demo", interval_seconds=3.0, loop_forever=True)
    yield
    stop_simulator("demo")
    await ws_manager.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    settings.validate_production_security()
    is_prod = settings.is_production

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()] or ["*"]
    allow_creds = origins != ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_creds,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth_router.router)
    app.include_router(fan_router.router)
    app.include_router(matches_router.router)
    app.include_router(lab_router.router)
    app.include_router(admin_router.router)
    app.include_router(ws_router.router)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "app": settings.app_name, "environment": settings.environment}

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/")
        def serve_index(current_user: User | None = Depends(get_optional_user)):
            if current_user is None:
                return RedirectResponse(url="/login", status_code=302, headers={"Cache-Control": "no-store"})
            return FileResponse(str(STATIC_DIR / "index.html"), headers={"Cache-Control": "no-store"})

        @app.get("/login")
        def serve_login(current_user: User | None = Depends(get_optional_user)):
            if current_user is not None:
                return RedirectResponse(url="/", status_code=302, headers={"Cache-Control": "no-store"})
            return FileResponse(str(STATIC_DIR / "login.html"), headers={"Cache-Control": "no-store"})

        @app.get("/logout")
        def serve_logout():
            resp = RedirectResponse(url="/login", status_code=302, headers={"Cache-Control": "no-store"})
            resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
            return resp

        @app.get("/admin")
        def serve_admin(current_user: User | None = Depends(get_optional_user)):
            if current_user is None:
                return RedirectResponse(url="/login", status_code=302, headers={"Cache-Control": "no-store"})
            if current_user.role != "admin":
                return RedirectResponse(url="/", status_code=302, headers={"Cache-Control": "no-store"})
            return FileResponse(str(STATIC_DIR / "admin.html"), headers={"Cache-Control": "no-store"})

        @app.get("/manifest.webmanifest")
        def serve_manifest():
            return FileResponse(
                str(STATIC_DIR / "manifest.webmanifest"),
                media_type="application/manifest+json",
            )

        @app.get("/sw.js")
        def serve_sw():
            return FileResponse(
                str(STATIC_DIR / "sw.js"),
                media_type="application/javascript",
                headers={"Service-Worker-Allowed": "/"},
            )

    return app


app = create_app()
