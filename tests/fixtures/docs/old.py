def load(user, path):
    if not authorize(user):
        raise PermissionError("forbidden")
    try:
        return open(path).read()
    except OSError:
        return ""
