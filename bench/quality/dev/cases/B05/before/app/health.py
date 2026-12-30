def check(url):
    resp = http.get(url)
    if resp.status != 200:
        return False
    return True
