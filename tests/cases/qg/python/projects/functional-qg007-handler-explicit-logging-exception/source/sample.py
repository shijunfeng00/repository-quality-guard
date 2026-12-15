import logging
def sample():
    try:
        work()
    except Exception:
        logging.exception("Failed")
