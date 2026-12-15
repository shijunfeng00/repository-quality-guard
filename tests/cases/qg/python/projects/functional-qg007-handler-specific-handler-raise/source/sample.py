def sample():
    try:
        work()
    except ValueError as caught:
        raise RuntimeError("invalid") from caught
