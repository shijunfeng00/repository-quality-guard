def sample():
    try:
        work()
    except Exception as caught:
        print(lambda: caught)
