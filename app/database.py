from contextlib import contextmanager
from typing import Generator

import psycopg
from psycopg.rows import dict_row

from app.config import DATABASE_URL


def get_connection() -> psycopg.Connection:
    """Open and return a new database connection."""
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


@contextmanager
def get_db() -> Generator[psycopg.Connection, None, None]:
    """Context manager that yields a connection and commits on success."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def check_connection() -> tuple[bool, str]:
    """Ping the database. Returns (connected, message)."""
    try:
        with get_db() as conn:
            conn.execute("SELECT 1")
        return True, "Connected"
    except Exception as exc:
        return False, str(exc)
