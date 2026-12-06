def warm(cache):
    # nothing to warm when cache is unset
    if cache is None:
        return
    cache.prefetch()
