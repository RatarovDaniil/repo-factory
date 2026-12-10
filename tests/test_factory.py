"""End-to-end tests: drive the `factory` command against fake projects, with real git."""

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "sticker-board"

ADD_BOARD = """\
name: add-board
why: Stickers need somewhere to live.
fix: []
change:
  Board@0:
    - add_object: {}
    - add_field: { name: name, type: string }
    - add_operation: { name: create, input: { name: string }, output: Board, note: "creates a board" }
    - add_operation: { name: get, input: { id: id }, output: Board, note: "returns the board or fails" }
"""

ADD_STICKER = """\
name: add-sticker
why: The thing people put on boards.
fix:
  - Board@1
change:
  Sticker@0:
    - add_object: {}
    - add_uses: Board
    - add_field: { name: title, type: string }
    - add_field: { name: board_id, type: ref(Board) }
    - add_operation:
        name: create
        input: { title: string, board_id: ref(Board) }
        output: Sticker
        note: "creates a sticker on an existing board"
"""

CODE = {
    "objects/board/operations/create.py": """\
import sqlite3

from ..generated import store
from ..generated.model import Board


def create(db: sqlite3.Connection, name: str) -> Board:
    return store.insert(db, name=name)
""",
    "objects/board/operations/get.py": """\
import sqlite3

from ..generated import store
from ..generated.model import Board


def get(db: sqlite3.Connection, id: int) -> Board:
    found = store.get(db, id)
    if found is None:
        raise LookupError(id)
    return found
""",
    "objects/board/tests/create_test.py": """\
from objects import board


def test_create(db):
    assert board.create(db, "A").name == "A"
""",
    "objects/board/tests/get_test.py": """\
from objects import board


def test_get(db):
    assert board.get(db, board.create(db, "A").id).name == "A"
""",
    "objects/sticker/operations/create.py": """\
import sqlite3

from objects import board

from ..generated import store
from ..generated.model import Sticker


def create(db: sqlite3.Connection, title: str, board_id: int) -> Sticker:
    board.get(db, board_id)
    return store.insert(db, title=title, board_id=board_id)
""",
    "objects/sticker/tests/create_test.py": """\
from objects import board, sticker


def test_create(db):
    b = board.create(db, "A")
    assert sticker.create(db, "x", b.id).board_id == b.id
""",
}


def factory(root: Path, *args: str):
    result = subprocess.run(
        [sys.executable, "-m", "factory", "-C", str(root), *args], capture_output=True, text=True, cwd=REPO
    )
    return result.returncode, result.stdout + result.stderr


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=test", "-c", "user.email=test@example.com", *args],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def write(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)


def commit(root: Path, message: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-m", message)


def failed(output: str) -> list[str]:
    return [line.split()[1] for line in output.splitlines() if line.startswith("FAIL ")]


@pytest.fixture
def empty(tmp_path):
    root = tmp_path / "shop"
    code, out = factory(REPO, "new-repo", "--legacy", str(root))
    assert code == 0, out
    commit(root, "init")
    return root


@pytest.fixture
def shop(empty):
    """A project on main with Board and Sticker merged, and a fresh work branch."""
    write(empty, {"changes/0001-add-board.yaml": ADD_BOARD, "changes/0002-add-sticker.yaml": ADD_STICKER})
    assert factory(empty, "apply")[0] == 0
    write(empty, CODE)
    code, out = factory(empty, "validate")
    assert code == 0, out
    commit(empty, "board and sticker")
    git(empty, "switch", "-c", "work")
    return empty


# ---------------------------------------------------------------- the happy path


def test_example_project_is_valid():
    code, out = factory(EXAMPLE, "validate", "--no-confine")
    assert code == 0, out
    assert "10 passed" in out


def test_new_repo_is_valid_and_empty(empty):
    code, out = factory(empty, "validate")
    assert code == 0, out
    assert (empty / ".github/workflows/validate.yml").is_file()
    assert (empty / "CLAUDE.md").is_file()


def test_full_flow_of_one_change(empty):
    code, out = factory(empty, "new-change", "add-board")
    assert code == 0, out
    assert git(empty, "branch", "--show-current").strip() == "change/0001-add-board"

    code, out = factory(empty, "validate")  # the untouched template is not a valid change
    assert code == 1 and "`why` must say" in out

    write(empty, {"changes/0001-add-board.yaml": ADD_BOARD})
    code, out = factory(empty, "apply")
    assert code == 0 and "stub     objects/board/operations/create.py" in out
    assert "CREATE TABLE" in (empty / "migrations/0001_add_board.sql").read_text()

    code, out = factory(empty, "validate")  # stubs are not an implementation
    assert code == 1 and failed(out) == ["tests"] and "NotImplementedError" in out

    write(empty, {k: v for k, v in CODE.items() if k.startswith("objects/board/")})
    code, out = factory(empty, "validate", "--base", "main")
    assert code == 0, out
    assert "1 new change file(s)" in out and "2 passed" in out


def test_second_change_touches_only_what_it_declares(shop):
    write(
        shop,
        {
            "changes/0003-sticker-due-date.yaml": """\
name: sticker-due-date
why: Teams want to see overdue stickers.
fix:
  - Board@1
change:
  Sticker@1:
    - add_field: { name: due_date, type: optional(date) }
    - change_operation: { name: create, add_input: { due_date: optional(date) }, note: "stores due_date" }
"""
        },
    )
    assert factory(shop, "apply")[0] == 0
    code, out = factory(shop, "validate")  # the signature no longer matches object.yaml
    assert failed(out) == ["structure"] and "must take exactly (db, title, board_id, due_date)" in out

    write(
        shop,
        {
            "objects/sticker/operations/create.py": CODE["objects/sticker/operations/create.py"]
            .replace("board_id: int)", "board_id: int, due_date=None)")
            .replace("board_id=board_id)", "board_id=board_id, due_date=due_date)")
        },
    )
    code, out = factory(shop, "validate")
    assert code == 0, out
    assert "version: 2" in (shop / "objects/sticker/object.yaml").read_text()
    assert "ADD COLUMN" in (shop / "migrations/0003_sticker_due_date.sql").read_text()


# ---------------------------------------------------------------- what validation catches


def test_undeclared_code_change_is_rejected(shop):
    path = shop / "objects/board/operations/get.py"
    path.write_text(path.read_text().replace("LookupError(id)", "KeyError(id)"))
    code, out = factory(shop, "validate")
    assert failed(out) == ["confined"]
    assert "objects/board/operations/get.py: changed, but no new change file declares it" in out
    assert "change_operation: { name: get" in out


def test_declaring_the_change_makes_it_legal(shop):
    path = shop / "objects/board/operations/get.py"
    path.write_text(path.read_text().replace("LookupError(id)", "KeyError(id)"))
    write(
        shop,
        {
            "changes/0003-board-get-error.yaml": """\
name: board-get-error
why: Callers expect KeyError.
change:
  Board@1:
    - change_operation: { name: get, note: "raises KeyError for a missing board" }
"""
        },
    )
    assert factory(shop, "apply")[0] == 0
    code, out = factory(shop, "validate")
    assert code == 0, out
    assert "version: 2" in (shop / "objects/board/object.yaml").read_text()


def test_hand_edited_generated_file_is_rejected(shop):
    path = shop / "objects/board/generated/model.py"
    path.write_text(path.read_text() + "    extra: str = ''\n")
    code, out = factory(shop, "validate")
    assert failed(out) == ["derived"]


def test_hand_edited_object_yaml_is_rejected(shop):
    path = shop / "objects/board/object.yaml"
    path.write_text(path.read_text().replace("version: 1", "version: 9"))
    assert failed(factory(shop, "validate")[1]) == ["derived"]


def test_editing_a_merged_change_file_is_rejected(shop):
    path = shop / "changes/0001-add-board.yaml"
    path.write_text(path.read_text().replace("somewhere to live", "a home"))
    code, out = factory(shop, "validate")
    assert failed(out) == ["confined"] and "cannot be edited or deleted" in out


def test_stale_version_is_rejected(shop):
    write(
        shop,
        {
            "changes/0003-late.yaml": """\
name: late
why: Written against an old Board.
fix:
  - Sticker@1
change:
  Board@0:
    - change_operation: { name: get, note: "x" }
"""
        },
    )
    code, out = factory(shop, "validate")
    assert failed(out) == ["changes"] and "Board@0: is stale, Board is now at version 1" in out


def test_stale_fix_is_rejected(shop):
    write(
        shop,
        {
            "changes/0003-late.yaml": """\
name: late
why: Relies on an old Sticker.
fix:
  - Sticker@0
change:
  Board@1:
    - change_operation: { name: get, note: "x" }
"""
        },
    )
    assert "fix: Sticker@0 is stale" in factory(shop, "validate")[1]


def test_import_of_an_object_not_in_uses_is_rejected(shop):
    path = shop / "objects/board/operations/get.py"
    path.write_text("from objects import sticker\n" + path.read_text())
    code, out = factory(shop, "validate")
    assert "imports" in failed(out) and "Board does not use it" in out


def test_reaching_inside_another_object_is_rejected(shop):
    path = shop / "objects/sticker/operations/create.py"
    path.write_text("from objects.board.generated import store as board_store\n" + path.read_text())
    code, out = factory(shop, "validate")
    assert "imports" in failed(out) and "reaches inside `board`" in out


def test_third_party_import_needs_allowing(shop):
    path = shop / "objects/board/operations/get.py"
    path.write_text("import yaml\n" + path.read_text())
    code, out = factory(shop, "validate", "--no-confine")
    assert failed(out) == ["imports"] and "allowed_imports" in out
    toml = shop / "factory.toml"
    toml.write_text(toml.read_text().replace("allowed_imports = []", 'allowed_imports = ["yaml"]'))
    assert factory(shop, "validate", "--no-confine")[0] == 0


def test_code_outside_objects_is_rejected(shop):
    write(shop, {"helpers.py": "x = 1\n", "objects/board/operations/extra.py": "y = 2\n"})
    code, out = factory(shop, "validate", "--no-confine")
    assert failed(out) == ["structure"]
    assert "helpers.py: code must live inside an object" in out
    assert "objects/board/operations/extra.py: unexpected file" in out


def test_failing_test_fails_validation(shop):
    path = shop / "objects/board/tests/get_test.py"
    path.write_text(path.read_text().replace('== "A"', '== "B"'))
    assert failed(factory(shop, "validate", "--no-confine")[1]) == ["tests"]


@pytest.mark.parametrize(
    "ops, message",
    [
        ("- add_field: { name: size, type: int }", "existing records need a value"),
        ("- add_field: { name: owner, type: ref(Board) }", "must be optional(ref(Board))"),
        ("- add_field: { name: name, type: string }", "field name already exists"),
        ("- add_field: { name: tag_id, type: optional(ref(Tag)) }", "Board does not use it"),
        ("- remove_field: { name: name }", "confirm with `drops_data: true`"),
        ("- rename_field: { name: name }", "unknown operation 'rename_field'"),
        ("- change_operation: { name: get }", "is missing ['note']"),
        ("- add_operation: { name: get, output: Board, note: x }", "operation get already exists"),
        ("- remove_object: { drops_data: true }", "Sticker uses Board, which does not exist"),
    ],
)
def test_illegal_changes_are_rejected(shop, ops, message):
    write(shop, {"changes/0003-bad.yaml": f"name: bad\nwhy: testing\nchange:\n  Board@1:\n    {ops}\n"})
    code, out = factory(shop, "validate")
    assert code == 1 and message in out, out


def test_gap_in_numbering_is_rejected(shop):
    write(shop, {"changes/0005-skip.yaml": "name: skip\nwhy: x\nchange:\n  Board@1:\n    - change_internal: { note: x }\n"})
    assert "numbered without gaps" in factory(shop, "validate")[1]


# ---------------------------------------------------------------- removing things, internal helpers


def test_remove_operation_field_and_object(shop):
    write(
        shop,
        {
            "changes/0003-cleanup.yaml": """\
name: cleanup
why: Stickers are gone and boards no longer need get.
change:
  Sticker@1:
    - remove_object: { drops_data: true }
  Board@1:
    - remove_operation: { name: get }
    - add_field: { name: archived, type: optional(bool) }
    - change_internal: { note: "shared name cleaning" }
"""
        },
    )
    code, out = factory(shop, "apply")
    assert code == 0, out
    assert not (shop / "objects/sticker").exists()
    assert not (shop / "objects/board/operations/get.py").exists()
    assert (shop / "objects/board/internal.py").is_file()
    code, out = factory(shop, "validate")
    assert code == 0, out


# ---------------------------------------------------------------- migrations keep data


def test_migrations_keep_existing_data(shop):
    write(
        shop,
        {
            "changes/0003-reshape.yaml": """\
name: reshape
why: Exercise every kind of migration on a table that has rows.
change:
  Sticker@1:
    - add_field: { name: color, type: string, default: "yellow" }
    - add_field: { name: done, type: bool, default: false }
    - add_field: { name: due_date, type: optional(date) }
    - add_field: { name: parent_id, type: optional(ref(Sticker)) }
    - remove_field: { name: board_id, drops_data: true }
    - remove_uses: Board
    - remove_field: { name: due_date, drops_data: true }
    - change_operation: { name: create, remove_input: [board_id], note: "no board any more" }
"""
        },
    )
    code, out = factory(shop, "apply")
    assert code == 0, out
    migrations = sorted((shop / "migrations").glob("*.sql"))
    assert [m.name[:4] for m in migrations] == ["0001", "0002", "0003"]

    db = sqlite3.connect(":memory:")
    db.execute("PRAGMA foreign_keys = ON")
    for migration in migrations[:2]:
        db.executescript(migration.read_text())
    db.execute("INSERT INTO board (name) VALUES ('A')")
    db.execute("INSERT INTO sticker (title, board_id) VALUES ('keep me', 1)")
    db.commit()
    db.executescript(migrations[2].read_text())
    assert db.execute('SELECT id, title, color, done, parent_id FROM "sticker"').fetchall() == [
        (1, "keep me", "yellow", 0, None)
    ]
    columns = [row[1] for row in db.execute('PRAGMA table_info("sticker")')]
    assert columns == ["id", "title", "color", "done", "parent_id"]
