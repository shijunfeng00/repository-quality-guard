def sample(logger):
    try:
        work()
    except Exception as caught:
        logger.error("failed %s", caught)
