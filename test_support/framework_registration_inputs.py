"""Source inputs shared with the graph rule ledger cases."""

MODEL_SOURCE = """from pydantic import BaseModel, field_validator as validate
class Route(BaseModel):
    value: int
    @validate('value')
    @classmethod
    def _hook(cls, value):
        return value
"""
SQL_SOURCE = """from sqlalchemy import event as events
from sqlalchemy.ext.asyncio import create_async_engine

def setup(url):
    engine = create_async_engine(url)
    @events.listens_for(engine.sync_engine, 'connect')
    def _hook(connection, record):
        connection.close()
    return engine
"""
