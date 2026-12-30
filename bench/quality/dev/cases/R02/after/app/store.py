import threading

_lock = threading.Lock()


def write_record(db, record):
    _lock.acquire()
    db.insert(record)
    db.flush()
    _lock.release()
