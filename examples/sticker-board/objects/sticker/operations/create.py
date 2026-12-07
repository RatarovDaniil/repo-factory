import sqlite3
from datetime import date

from objects import board

from ..generated import store
from ..generated.model import Sticker


def create(
    db: sqlite3.Connection, title: str, board_id: int, due_date: date | None = None
) -> Sticker:
    board.get(db, board_id)  # fails if the board does not exist
    return store.insert(db, title=title, board_id=board_id, due_date=due_date)
