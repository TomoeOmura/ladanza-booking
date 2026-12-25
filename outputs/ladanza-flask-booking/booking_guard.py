"""Serialize calendar booking writes across threads and workers on this service."""
from contextlib import contextmanager
from functools import wraps
import fcntl
import os
import tempfile
import threading
import time

_lock = threading.RLock()


@contextmanager
def booking_lock():
    # Render runs one instance. flock also covers multiple workers on that instance.
    with _lock:
        path = os.path.join(tempfile.gettempdir(), "ladanza-calendar-booking.lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            until = time.monotonic() + 8
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        raise TimeoutError("Booking service is busy")
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)


def serialized(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        from flask import jsonify
        try:
            with booking_lock():
                return function(*args, **kwargs)
        except TimeoutError:
            return jsonify({"detail": "ほかの予約を保存中です。少し待って同じ操作をお試しください"}), 503
    return wrapped
