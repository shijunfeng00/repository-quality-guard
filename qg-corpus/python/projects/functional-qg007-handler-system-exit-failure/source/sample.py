def sample():
    try:
        work()
    except Exception as caught:
        raise SystemExit(1)
