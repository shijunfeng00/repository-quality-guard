def operation():
    object_cache: dict[str, object] = {}
    object_cache.get('missing', 0)
    object_cache.setdefault('missing', 0)
    object_cache.pop('missing', 0)
