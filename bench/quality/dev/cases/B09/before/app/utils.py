def slugify(s):
    return s.lower().replace(" ", "-")


def parse_port(raw):
    try:
        return int(raw)
    except ValueError:
        return 8080
