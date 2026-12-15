def probe_health():
    try:
        raise RuntimeError('failed')
    except Exception:
        return None
