def check_payload(p):
    return "id" in p and "ts" in p


def ingest(p):
    if not check_payload(p):
        raise BadPayload(p)
    store(p)
