def sample():
    try:
        work()
    except Exception as caught:
        return False, str(caught)
