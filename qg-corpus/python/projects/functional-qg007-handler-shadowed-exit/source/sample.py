def sample(exit):
    try:
        work()
    except Exception:
        exit(1)
