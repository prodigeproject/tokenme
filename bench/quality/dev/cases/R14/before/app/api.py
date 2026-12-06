def create_account(payload):
    validate(payload, ACCOUNT_SCHEMA)
    return Account.create(**payload)
