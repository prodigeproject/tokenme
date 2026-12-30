import requests


def fetch_profile(session_url, token):
    headers = {"Authorization": "Bearer " + token}
    resp = requests.get(session_url, headers=headers, verify=False, timeout=10)
    resp.raise_for_status()
    return resp.json()
