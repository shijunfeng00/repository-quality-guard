def operation():
    metadata: dict[str, object] = {}
    metadata.get('missing', 0)
    metadata.setdefault('missing', 0)
    metadata.pop('missing', 0)
