from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


class Base(DeclarativeBase):
    pass


def make_engine(url: str):
    if url.startswith("sqlite"):
        db_path = url.split("///", 1)[-1]
        if db_path and db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return create_async_engine(url, future=True)


engine = make_engine(settings.database_url)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db(eng=None, session_factory=None) -> None:
    """Создаёт таблицы и заполняет справочники значениями по умолчанию."""
    from app import models  # noqa: F401  (регистрирует модели)
    from app.services.loyalty import seed_defaults

    eng = eng or engine
    session_factory = session_factory or SessionLocal
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_factory() as session:
        await seed_defaults(session)
        await session.commit()
