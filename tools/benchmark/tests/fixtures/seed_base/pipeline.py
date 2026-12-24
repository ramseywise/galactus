"""A synthetic clean base for the seed applier tests. Nothing here is a real project."""


def fetch(client, url):
    response = client.get(url, timeout=5)
    return response.text


def total(prices):
    return sum(prices)


def label(tenant, name):
    return f"{tenant}:{name}"


def parse(raw):
    try:
        return int(raw)
    except ValueError:
        return None
