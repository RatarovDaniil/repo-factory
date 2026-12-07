import sqlite3

from ..generated import store
from ..generated.model import Board


def get(db: sqlite3.Connection, id: int) -> Board:
    board = store.get(db, id)
    if board is None:
        raise LookupError(f"board {id} does not exist")
    return board
