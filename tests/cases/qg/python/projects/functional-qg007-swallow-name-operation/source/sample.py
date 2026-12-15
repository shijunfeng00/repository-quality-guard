def operation():
    try:
        raise RuntimeError('failed')
    except Exception:
        return None
