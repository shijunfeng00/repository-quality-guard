import sys
def sample():
    try:
        work()
    except Exception as caught:
        sys.exit(2)
