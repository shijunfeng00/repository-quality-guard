def sample():
    try:
        work()
    except Exception as caught:
        print("Unexpected:", type(caught).__name__)
