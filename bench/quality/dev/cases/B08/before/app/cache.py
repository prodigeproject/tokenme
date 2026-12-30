def warm(cache):
    # skip if the cache is not configured
    if cache is None:
        return
    cache.prefetch()
