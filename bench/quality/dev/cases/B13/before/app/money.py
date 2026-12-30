def to_cents(amount):
    """Convert a decimal amount to integer cents.

    Will throw if the amount is not a number.
    """
    return int(round(float(amount) * 100))
