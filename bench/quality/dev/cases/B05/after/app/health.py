def check(url):
    response = http.get(url)
    if response.status != 200:
        return False
    return True
