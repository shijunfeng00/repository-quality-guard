def operation():
    unusual_value: dict[str, object] = {}
    unusual_value.get('missing', 0)
    unusual_value.setdefault('missing', 0)
    unusual_value.pop('missing', 0)
