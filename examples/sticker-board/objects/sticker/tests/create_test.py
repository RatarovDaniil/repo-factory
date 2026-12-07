from datetime import date

import pytest

from objects import board, sticker
from objects.sticker.generated import store


def test_create_puts_the_sticker_on_the_board(db):
    b = board.create(db, "Team A")
    s = sticker.create(db, "Fix login", b.id)
    assert (s.title, s.board_id, s.due_date) == ("Fix login", b.id, None)


def test_create_stores_due_date_when_given(db):
    b = board.create(db, "Team A")
    s = sticker.create(db, "Fix login", b.id, due_date=date(2027, 1, 15))
    assert store.get(db, s.id).due_date == date(2027, 1, 15)


def test_create_fails_for_missing_board(db):
    with pytest.raises(LookupError):
        sticker.create(db, "Fix login", 999)
