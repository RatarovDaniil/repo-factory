import sqlite3

from ..generated import store
from ..generated.model import Board


def create(db: sqlite3.Connection, name: str) -> Board:
    name = name.strip()
    if not name:
        raise ValueError("board name must not be empty")
    return store.insert(db, name=name)
