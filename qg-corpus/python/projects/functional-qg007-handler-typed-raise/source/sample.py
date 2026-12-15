def sample():
    try:
        work()
    except Exception as caught:
        raise ValueError("broken") from caught
