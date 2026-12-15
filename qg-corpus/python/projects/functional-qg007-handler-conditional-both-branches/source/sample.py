def sample(flag):
    try:
        work()
    except Exception as caught:
        if flag:
            print(caught)
        else:
            raise RuntimeError("failed") from caught
