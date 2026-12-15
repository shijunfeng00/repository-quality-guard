import logging
def sample(logging):
    try:
        work()
    except Exception:
        logging.exception("problem")
