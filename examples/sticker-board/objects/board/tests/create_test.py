import pytest

from objects import board


def test_create_trims_the_name(db):
    assert board.create(db, "  Team A ").name == "Team A"


def test_create_rejects_empty_name(db):
    with pytest.raises(ValueError):
        board.create(db, "   ")
