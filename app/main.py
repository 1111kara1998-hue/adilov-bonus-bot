"""Точка входа: веб-панель + Telegram-бот + планировщик в одном процессе.

Запуск:  python -m app.main
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.bot.handlers import router as bot_router
from app.config import settings
from app.db import init_db
from app.notify import set_bot
from app.scheduler import scheduler_loop
from app.web.auth import LoginRequired, OwnerRequired
from app.web.routes import router as web_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    tasks = []
    bot = None
    if settings.bot_token:
        bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        set_bot(bot)
        dp = Dispatcher()
        dp.include_router(bot_router)
        tasks.append(asyncio.create_task(dp.start_polling(bot, handle_signals=False)))
        log.info("Бот запущен")
    else:
        log.warning("BOT_TOKEN не задан — работает только веб-панель")
    tasks.append(asyncio.create_task(scheduler_loop()))
    yield
    for t in tasks:
        t.cancel()
    if bot:
        await bot.session.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Adilov Dental Bonus", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(
        SessionMiddleware, secret_key=settings.secret_key, max_age=12 * 3600,
        same_site="lax", https_only=False,
    )
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "web" / "static")), name="static")
    app.include_router(web_router)

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, exc):
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(OwnerRequired)
    async def _owner(request: Request, exc):
        request.session["flash"] = [*request.session.get("flash", []), ["error", "Раздел доступен только владельцу"]]
        return RedirectResponse("/", status_code=303)

    return app


app = create_app()

if __name__ == "__main__":
    if settings.secret_key == "change-me":
        log.warning("SECRET_KEY не изменён — задайте его в .env перед запуском в работу!")
    uvicorn.run(app, host=settings.web_host, port=settings.web_port, proxy_headers=True)
