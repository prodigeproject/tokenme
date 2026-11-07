import json


def load_config(raw):
    try:
        cfg = json.loads(raw)
    except ValueError as exc:
        log.warning("bad config: %s", exc)
        cfg = {}
    return cfg
