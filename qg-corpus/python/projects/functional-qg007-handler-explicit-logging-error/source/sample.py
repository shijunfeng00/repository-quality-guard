import logging
def sample():
    try:
        work()
    except Exception as caught:
        logging.error("failed: %s", caught)
