import pytest

from objects import board


def test_get_returns_the_board(db):
    created = board.create(db, "Team A")
    assert board.get(db, created.id) == created


def test_get_fails_for_missing_board(db):
    with pytest.raises(LookupError):
        board.get(db, 999)
