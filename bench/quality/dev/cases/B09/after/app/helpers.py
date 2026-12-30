def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def parse_port(raw):
    try:
        return int(raw)
    except ValueError:
        return 8080
