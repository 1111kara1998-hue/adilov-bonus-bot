import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["BOT_TOKEN"] = ""
import tempfile
_TMP = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP}/test.db"
os.environ["ADMIN_CHAT_ID"] = "-100500"
os.environ["BOT_USERNAME"] = "adilov_test_bot"

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from app.db import init_db  # noqa: E402


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await init_db(engine, factory)
    async with factory() as s:
        yield s
    await engine.dispose()
