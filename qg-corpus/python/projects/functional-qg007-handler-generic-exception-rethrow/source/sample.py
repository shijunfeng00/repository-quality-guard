def sample():
    try:
        work()
    except Exception as caught:
        raise Exception(str(caught))
