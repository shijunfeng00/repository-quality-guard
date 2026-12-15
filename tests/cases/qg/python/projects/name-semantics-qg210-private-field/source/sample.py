class Box:
    def __init__(receiver):
        old = receiver.__token
        receiver.__token = 1
