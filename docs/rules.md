# Reference

## Project layout

```
factory.toml                 # factory version, allowed third-party imports
changes/NNNN-name.yaml       # the history; source of truth
migrations/NNNN_name.sql     # generated, one per change that alters the schema
conftest.py                  # generated; gives tests a `db` with all migrations applied
objects/<object>/
  object.yaml                # generated; current shape and version
  __init__.py                # generated; the public interface
  generated/model.py         # generated; the data class
  generated/store.py         # generated; insert, get, find, update, delete
  operations/<operation>.py  # hand-written; defines the function <operation>(db, ...)
  tests/<operation>_test.py  # hand-written
  internal.py                # hand-written, optional; helpers shared inside the object
```

No Python file may live outside `objects/`. Something that stores nothing, such
as a sync job, is still an object: it has operations and no fields.

## Change files

```yaml
name: sticker-due-date        # same as in the file name
why: One sentence.            # required
fix:                          # objects relied on, with their current version
  - Board@1
change:                       # objects edited, with their current version
  Sticker@1:
    - <operation>: <arguments>
```

- Files are numbered `0001`, `0002`, ... without gaps.
- Each object under `change` goes up by exactly one version.
- A new object is written `Name@0` and starts with `add_object`.
- If `main` moved an object to a newer version than the file names, the change
  is stale and validation fails until the file is updated.
- Merged change files are never edited. To fix a bug, write a new change.

## Operations

| Operation | Arguments | Effect |
|---|---|---|
| `add_object` | `{}` | Creates the object. Must be first, on `Name@0`. |
| `remove_object` | `{ drops_data: true }` | Deletes the object, its code and its table. |
| `add_field` | `{ name, type, default? }` | Adds a field. On an existing object the type must be optional or have a `default`. |
| `remove_field` | `{ name, drops_data: true }` | Removes a field and its data. |
| `add_operation` | `{ name, input?, output, note }` | Adds an operation; `factory apply` creates a stub and a test stub. |
| `change_operation` | `{ name, note, add_input?, remove_input?, output? }` | Allows the operation's code and tests to change. |
| `remove_operation` | `{ name }` | Removes the operation and its files. |
| `add_uses` | `ObjectName` | Allows this object to import and refer to another. |
| `remove_uses` | `ObjectName` | Withdraws that. |
| `change_internal` | `{ note }` | Allows `internal.py` and `tests/internal_test.py` to change. |

`note` says in words what the behaviour is. The precise definition is the
operation's code and tests.

## Types

| Type | Where | Python | Database |
|---|---|---|---|
| `string`, `int`, `float`, `bool`, `date` | anywhere | `str`, `int`, `float`, `bool`, `date` | `TEXT`, `INTEGER`, `REAL`, `INTEGER`, `TEXT` |
| `ref(Board)` | anywhere | `int` | `INTEGER REFERENCES board(id)` |
| `optional(T)` | anywhere | `T \| None` | nullable |
| `id` | inputs and outputs | `int` | |
| `Board`, `list(Board)`, `none` | outputs | the data class, a list of it, `None` | |

Every object has an `id` field automatically.

## Using another object

```python
from objects import board          # allowed only if `uses` lists Board

def move(db, id, board_id):
    board.get(db, board_id)        # operations and the data class, nothing else
```

Importing `objects.board.generated` or `objects.board.operations` from another
object is rejected. Third-party packages must be listed in `allowed_imports` in
`factory.toml`.

## When a change ripples

If you change `Board.get` and Sticker's tests still pass untouched, nothing more
is needed. If Sticker's code must change to keep working, validation blocks the
edit until Sticker is listed under `change` too. A ripple always shows up in
the change file.

## Storage

Version 0.1 generates SQLite: plain SQL migrations and a `store` module per
object. Operations receive the connection as their first argument, `db`.

## CI

A project's workflow checks out the code with full history and runs the action:

```yaml
- uses: actions/checkout@v4
  with: { fetch-depth: 0 }
- uses: RatarovDaniil/repo-factory@v0.1.0
```

The tag must match `factory_version` in `factory.toml`.
