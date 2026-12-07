# repo-factory

A way to structure repositories so that most code can be written by agents and
still be reviewed by humans. Every project built with it has the same layout,
and every pull request is a small, readable file that says which objects change
and how.

## The idea in one example

All code lives in objects. An object has fields and operations:

```
objects/sticker/
  object.yaml          # the shape: fields and operations   (written by the factory)
  generated/           # data class and database access      (written by the factory)
  operations/move.py   # one file per operation              (written by you or an agent)
  tests/move_test.py   # one test file per operation         (written by you or an agent)
```

A pull request starts with one change file:

```yaml
# changes/0003-sticker-due-date.yaml
name: sticker-due-date
why: Teams want to see overdue stickers.
fix:
  - Board@1                 # relied on; must still be at version 1 when this merges
change:
  Sticker@1:                # becomes Sticker@2
    - add_field: { name: due_date, type: optional(date) }
    - change_operation:
        name: create
        add_input: { due_date: optional(date) }
        note: "stores due_date when given"
```

From that file the factory writes the new `object.yaml`, the generated code and
the migration. The author then edits `operations/create.py` and its tests.
Validation rejects the pull request if anything else was touched, so a reviewer
who reads the change file knows the limits of the whole diff.

## Commands

| Command | What it does |
|---|---|
| `factory new-repo my-project` | Creates a new project with the layout, CI workflow, README and agent instructions. |
| `factory new-change sticker-due-date` | Creates a branch and a change file template with the current object versions. |
| `factory apply` | Writes `object.yaml`, generated code and migrations from `changes/`; creates stubs for new operations. |
| `factory validate` | Runs every check. CI runs exactly this. |

## What `factory validate` checks

| Check | Fails when |
|---|---|
| `changes` | A change file is malformed, uses an unknown operation, or names a version that is no longer current. |
| `derived` | A factory-written file differs from what the change files produce. |
| `structure` | Code lives outside an object, an operation has no file or no tests, or its parameters differ from `object.yaml`. |
| `imports` | An object imports another object it does not list under `uses`, or reaches past its public interface. |
| `confined` | The diff touches a hand-written file that no new change file declares, or edits a merged change file. |
| `tests` | Any test fails. |

## Install

```
pip install git+ssh://git@github.com/RatarovDaniil/repo-factory.git@v0.1.0
```

## More

- [docs/rules.md](docs/rules.md): the full reference for change files, types and migrations.
- [examples/sticker-board](examples/sticker-board): a small complete project.

## Developing the factory

```
python -m venv .venv && .venv/bin/pip install -e .
.venv/bin/pytest          # drives the commands against fake projects with real git
```
