import pytest

from objects import board, sticker
from objects.sticker.generated import store


def test_move_changes_the_board(db):
    a, b = board.create(db, "Team A"), board.create(db, "Team B")
    s = sticker.create(db, "Fix login", a.id)
    assert sticker.move(db, s.id, b.id).board_id == b.id
    assert store.get(db, s.id).board_id == b.id


def test_move_to_same_board_is_a_no_op(db):
    a = board.create(db, "Team A")
    s = sticker.create(db, "Fix login", a.id)
    assert sticker.move(db, s.id, a.id) == s


def test_move_fails_for_missing_target_board(db):
    a = board.create(db, "Team A")
    s = sticker.create(db, "Fix login", a.id)
    with pytest.raises(LookupError):
        sticker.move(db, s.id, 999)
