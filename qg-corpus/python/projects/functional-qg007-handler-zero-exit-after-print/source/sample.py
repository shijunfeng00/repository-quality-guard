def sample():
    try:
        work()
    except Exception as caught:
        print(caught)
        exit(0)
