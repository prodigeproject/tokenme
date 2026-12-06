import threading

_lock = threading.Lock()


def write_record(db, record):
    _lock.acquire()
    try:
        db.insert(record)
        db.flush()
    finally:
        _lock.release()
