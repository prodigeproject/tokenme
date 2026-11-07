import json


def load_config(raw):
    cfg = json.loads(raw)
    return cfg
