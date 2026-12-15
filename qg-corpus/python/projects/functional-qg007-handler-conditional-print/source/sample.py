def sample(quiet):
    try:
        work()
    except Exception as caught:
        if not quiet:
            print(caught)
        return 0
