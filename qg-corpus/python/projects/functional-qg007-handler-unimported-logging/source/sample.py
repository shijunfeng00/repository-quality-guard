def sample(logging):
    try:
        work()
    except Exception as caught:
        logging.exception("failed")
