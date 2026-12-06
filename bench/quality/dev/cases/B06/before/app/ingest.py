def validate_payload(p):
    return "id" in p and "ts" in p


def ingest(p):
    if not validate_payload(p):
        raise BadPayload(p)
    store(p)
