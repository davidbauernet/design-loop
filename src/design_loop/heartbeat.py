"""Maintain the writer fence while the controller waits on subprocesses."""

import sqlite3
import threading
from contextlib import contextmanager

from .storage import LeaseError, Ledger


@contextmanager
def heartbeat(controller):
    stop = threading.Event()
    failed = []
    limits = controller.config.limits

    def renew():
        try:
            with Ledger(controller.root) as worker:
                while not stop.wait(limits.heartbeat_seconds):
                    worker.renew_lease(
                        controller.pid, controller.token, limits.lease_seconds
                    )
        except (sqlite3.Error, RuntimeError, OSError) as exc:
            failed.append(exc)

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
    if failed:
        raise LeaseError("controller heartbeat failed") from failed[0]
