def operation():
    by_id: dict[str, object] = {}
    by_id.get('missing', 0)
    by_id.setdefault('missing', 0)
    by_id.pop('missing', 0)
