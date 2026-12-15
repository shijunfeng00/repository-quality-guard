def sample():
    try:
        work()
    except Exception as caught:
        print([caught for _ in ()])
