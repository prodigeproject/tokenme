def to_cents(amount):
    """Convert a decimal amount to integer cents.

    Non-numeric input propagates the float() ValueError.
    """
    return int(round(float(amount) * 100))
