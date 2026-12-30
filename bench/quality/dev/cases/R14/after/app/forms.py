class ContactForm:
    def clean(self, data):
        validate(data, CONTACT_SCHEMA)
        return data
