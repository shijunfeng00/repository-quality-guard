def sample(flag):
    try:
        work()
    except Exception as caught:
        if flag:
            raise RuntimeError("bad") from caught
        return 0
