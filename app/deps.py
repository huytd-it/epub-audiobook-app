from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager

from fastapi import Request

logger = logging.getLogger(__name__)


@contextmanager
def locked_conn(request: Request):
    """Acquire the shared db_lock and yield the shared sqlite3 connection, mirroring how the
    worker guards every access to the same connection (see app/worker.py)."""
    conn: sqlite3.Connection = request.app.state.conn
    lock: threading.Lock = request.app.state.db_lock
    with lock:
        try:
            yield conn
        except BaseException:
            # Route lỗi giữa chừng: bỏ phần ghi dở. Connection này sống suốt tiến trình,
            # transaction còn mở sẽ giữ write lock và mọi writer khác "database is locked".
            if conn.in_transaction:
                conn.rollback()
            raise
        if conn.in_transaction:
            logger.warning(
                "event=db.uncommitted_write method=%s path=%s",
                request.scope.get("method"), request.scope.get("path"),
            )
            conn.commit()
