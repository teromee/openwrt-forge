from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.db.base import Base

SQLITE_BUSY_TIMEOUT_MS = 15000


def create_db_engine(database_url: str) -> Engine:
    connect_args = (
        {"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_MS / 1000}
        if database_url.startswith("sqlite")
        else {}
    )
    engine = create_engine(database_url, connect_args=connect_args, future=True)

    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()

    return engine


engine: Engine = create_db_engine(settings.resolved_database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _apply_lightweight_migrations(target_engine: Engine) -> None:
    insp = inspect(target_engine)
    if "sites" in insp.get_table_names():
        cols = {col["name"] for col in insp.get_columns("sites")}
        if "enrollment_token_enc" not in cols:
            with target_engine.begin() as conn:
                conn.execute(text("ALTER TABLE sites ADD COLUMN enrollment_token_enc VARCHAR(512)"))


def init_db(target_engine: Engine | None = None) -> None:
    import app.db.models  # noqa: F401 — ensure models are registered on Base.metadata

    bound = target_engine or engine
    Base.metadata.create_all(bind=bound)
    _apply_lightweight_migrations(bound)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
