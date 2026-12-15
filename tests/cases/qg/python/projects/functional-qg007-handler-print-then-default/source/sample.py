def sample():
    try:
        work()
    except Exception as caught:
        print(caught)
        return 0
