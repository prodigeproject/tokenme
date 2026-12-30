def create(payload):
    validate(payload, CREATE_SCHEMA)
    return Model.create(**payload)


def a1():
    return 1


def a2():
    return 2


def a3():
    return 3


def export(rows):
    return to_csv(rows)
