import schema as contracts

def read(data: contracts.Payload):
    return data.get('note', '')
