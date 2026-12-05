import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.instagram import router as instagram_router
from app.core.config import settings
from app.core.logging_config import logger
from app.database.session import SessionLocal, init_db
from app.services.auto_publisher_service import process_due_scheduled_posts


async def _scheduler_loop():
    while True:
        await asyncio.sleep(30)
        db = SessionLocal()
        try:
            await process_due_scheduled_posts(db)
        except Exception as exc:
            logger.error("Scheduler loop error: %s", exc)
        finally:
            db.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    logger.info("CreatorPilot Instagram OAuth Tester backend started.")
    task = asyncio.create_task(_scheduler_loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    title="CreatorPilot – Instagram OAuth Connection Tester",
    version="1.0.0",
    lifespan=lifespan,
)

_cors_origins = [
    o.strip()
    for o in (settings.CORS_ORIGINS.split(",") if settings.CORS_ORIGINS else [])
    if o.strip()
]
for _origin in (settings.FRONTEND_URL, "http://localhost:3000", "http://127.0.0.1:3000"):
    if _origin and _origin not in _cors_origins:
        _cors_origins.append(_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(instagram_router)
