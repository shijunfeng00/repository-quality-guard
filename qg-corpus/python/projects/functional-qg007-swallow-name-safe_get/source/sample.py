def safe_get():
    try:
        raise RuntimeError('failed')
    except Exception:
        return None
