import sqlite3

from objects import board

from ..generated import store
from ..generated.model import Sticker


def move(db: sqlite3.Connection, id: int, board_id: int) -> Sticker:
    sticker = store.get(db, id)
    if sticker is None:
        raise LookupError(f"sticker {id} does not exist")
    if sticker.board_id == board_id:
        return sticker
    board.get(db, board_id)  # fails if the target board does not exist
    return store.update(db, sticker, board_id=board_id)
