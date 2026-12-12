"""Allow a Paper command to join a worker-owned transaction."""

from contextlib import contextmanager, nullcontext

from sqlalchemy.engine import Connection, Engine


@contextmanager
def command_transaction(database: Engine | Connection):
    if isinstance(database, Connection):
        if not database.in_transaction():
            raise ValueError("Paper commands require an active transaction")
        with database.begin_nested():
            yield database
    else:
        with database.begin() as connection:
            yield connection


def read_connection(database: Engine | Connection):
    return nullcontext(database) if isinstance(database, Connection) else database.connect()
