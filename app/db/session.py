from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import database_url


@lru_cache
def get_engine():
    return create_engine(database_url(), pool_pre_ping=True)


def new_session() -> Session:
    return sessionmaker(get_engine(), expire_on_commit=False)()


@contextmanager
def session_scope():
    session = new_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
