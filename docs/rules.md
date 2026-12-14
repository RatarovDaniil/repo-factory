# Reference

## Accepted state and proposals

The accepted branch contains `.factory/state.json`, `.factory/kinds.json`, the
project files, and the migrations. Each object and relationship has its own
iteration. An iteration identifies one state of an item, including the contents
and modes of its authored files. It is written as a count and a digest, for
example `3-9f2c41d07ab35e18`. The count goes up by one with each edit and is
there for people to read. The digest is taken from the item's state, and is what
the factory compares, so two different edits of `Board` at count 2 both read
`3-...` with different digests. Copy iterations from `factory catalog` or from
the object's `object.yaml`. Any edit to an item's authored files changes its
iteration, so run `factory apply` again before committing.

A proposal can change several items, and proposals that change unrelated items
can be accepted in either order. When a proposal is accepted, its declaration is
kept on the accepted branch as `changes/<proposal-id>.yaml`, so the purpose and
intent of every change stay readable there.

A proposal branch contains `.factory/proposal.yaml`, its proposed files, and the
generated results. The declaration uses these fields.

| Field | Meaning |
|---|---|
| `id` | A unique lowercase slug. It also supplies the name for a new migration. |
| `base` | The full commit ID of the accepted or pending snapshot used to prepare the proposal. |
| `purpose` | Why the proposal is needed. |
| `replaces` | The full revision of an earlier proposal being replaced, when applicable. |
| `objects` | Each object name maps to its base `iteration` (`null` for creation), `intent`, and its edits. |
| `relationships` | Each relationship ID maps to its base `iteration`, `intent`, and the new `value`. A value contains `kind`, `source`, `target`, and `attributes`. Use a null iteration for creation and a null value for removal. |
| `requires` | Explicit iteration pins for items the proposal relies on, keyed by `object/Name` or `relationship/id`. |

Objects of the built-in `application` kind use the operations below and generate
the Python and SQLite project files. Other kinds use the typed `fields` and
exact `files` changes declared for each object. A `files` entry maps a path to
its Git `mode` and `sha256` digest, or to `null` for removal. Kind definitions
in `.factory/kinds.json` constrain required fields, valid values, and editable
paths. Relationship definitions constrain endpoint kinds and can limit how
many links are allowed. An item's authored files stay under its own
`objects/<object>/` directory.

## Working with proposals locally

| Command | Use |
|---|---|
| `factory new-change NAME [--base REF] [--replace REV]` | Start from accepted state, choose a specific base, or replace a submitted proposal, optionally from a fresh base. |
| `factory apply` | Prepare the working tree from its declaration, including generated files. |
| `factory validate` | Check the declaration, proposed files, generated results, and project validation. |
| `factory submit [REF]` | Record a committed proposal as an exact revision. |
| `factory proposals` | List submitted proposals. |
| `factory catalog [REF]` | List objects, relationships and their iterations. Filter with `--kind`, `--id`, `--iteration`, or `--connection`. |
| `factory inspect REV` | View the proposal's intent, changed items and diff for a specific revision. |
| `factory review REV approve\|deny [--item KEY]` | Record a decision for a revision or a single item in that revision. |
| `factory checkout REF DEST` | Open an accepted or pending snapshot in a separate directory. |
| `factory take REV [--item KEY ...]` | Bring a whole proposal or selected items into the current private working copy. |
| `factory accept REV` | From a separate branch or detached checkout, publish an approved revision after checking the latest accepted item iterations and pins. |
| `factory upgrade` | Import a legacy project into the item-versioned format. |

Add `--remote origin` to `proposals`, `catalog`, `inspect`, `checkout`, `take`,
or `new-change` to use the published branch and proposal records. Use that remote
for `apply` and `validate` when preparing from a published pending base. Remote
operations leave local proposal records and the accepted local branch intact.

The catalog lists each `uses` link as its own versioned relationship. The
generated application descriptor also projects these links for existing
Python consumers.

Review decisions bind to the exact submitted commit. If the branch changes,
submit and review the new commit separately. When applying, the factory compares
the recorded before-iterations and explicit pins against current accepted state,
then checks that the result has the reviewed after-iterations. A pending base
may supply context for a proposal. Publication depends on matching item state
and pins. Accepted state carries the migration order, including the original
names and order of migrations imported by `factory upgrade`.

## Project layout

```
factory.toml                 # factory version, allowed third-party imports
.factory/state.json          # accepted item versions and ordered migration paths
.factory/kinds.json          # object and relationship rules
.factory/proposal.yaml       # declaration on a proposal branch
changes/<proposal-id>.yaml   # written on accept; the declaration of each accepted proposal
migrations/<proposal-id>.sql # generated when a proposal alters the schema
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

Write application Python under `objects/`. A sync job with no stored data is
also an object, with operations and no fields.

## Legacy change files

Projects created before the item-versioned format use numbered files under
`changes/`. Run `factory upgrade` to import accepted items, dependencies, and
ordered migrations. Keep the existing migration files in place during upgrade.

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
| `add_object` | `{}` | Creates the object. Use it first, on a new item with `iteration: null` (`Name@0` in a legacy change). |
| `remove_object` | `{ drops_data: true }` | Deletes the object, its code and its table. |
| `add_field` | `{ name, type, default? }` | Adds a field. On an existing object the type must be optional or have a `default`. |
| `remove_field` | `{ name, drops_data: true }` | Removes a field and its data. |
| `add_operation` | `{ name, input?, output, note }` | Adds an operation; `factory apply` creates a stub and a test stub. |
| `change_operation` | `{ name, note, add_input?, remove_input?, output? }` | Allows the operation's code and tests to change. |
| `remove_operation` | `{ name }` | Removes the operation and its files. |
| `add_uses` | `ObjectName` | Allows this object to import and refer to another. Declare the matching `uses` relationship in the proposal. |
| `remove_uses` | `ObjectName` | Withdraws that access. Declare removal of the matching `uses` relationship in the proposal. |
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
edit until the proposal declares the edits to Sticker too.

## Storage

The application kind generates plain SQL migrations and a `store` module per
object for SQLite. Operations receive the connection as their first argument, `db`.

## GitHub review and apply

Push the proposal branch and open a pull request against the accepted default
branch. **Validate factory proposal** checks the exact pull request head using
read-only permissions. Read the proposal declaration and file changes in the
pull request. Once the exact commit is submitted, `factory inspect REV --remote origin` shows
the before and after item states and its current review record.

In **Actions → Factory review and apply → Run workflow**, select the default
branch. Choose `submit` and supply the pull request number and full commit SHA.
The workflow checks the PR head, records the submitted revision, and shows its
item states and diff. Use `factory proposals --remote origin` to discover it.

After inspecting the submission, run `review` with the pull request number,
the same full SHA, and `approve` or `deny`. Leave the item blank for a whole
proposal decision, or enter its `object/Name` or `relationship/id` key. Review
checks the PR head again. Write-capable jobs stay at the trusted branch's commit
and read the proposal as Git data.

Use a separate run with `apply` and the full SHA approved as a whole to update
the accepted branch. The workflow on the protected default branch first
validates that exact stored submission in a read-only job. The write job
requires that validation to succeed and has its own environment authorization.
It rechecks the active review, item versions, dependencies and result before
publishing.

### Repository setup

1. Make the accepted branch the GitHub default branch. Install the generated
   workflows there. Pin `RatarovDaniil/repo-factory` to a trusted release commit
   with the proposal action before enabling writes. Control changes to the
   workflows and protect the branch against all other writers.
2. Create `factory-review` for submission and review and `factory-apply` for
   apply. In each, allow deployments only from the default branch and require approval by its
   designated reviewers. Enable **Prevent self-review** and disable administrator
   bypass of the environment rules. Verify that your repository's GitHub plan
   supports these protections.
3. Give each environment an environment secret named `FACTORY_WRITE_TOKEN` with
   repository Contents write access and a dedicated identity. Without that secret
   the jobs use the workflow's own GitHub token; this works only while the
   branch rules still let that token push, so it suits trials, not a branch
   closed to every other writer. Use GitHub branch
   rulesets to restrict creation, updates and deletion of
   `factory/proposals/`, `factory/submissions/`, `factory/reviews/`, and
   `factory/applied/` branches, including any nested names. Allow the review
   identity to create submissions and to create or update active proposals and
   reviews. Use separate deletion rulesets so other write permissions do not
   allow deletion. Restrict active proposal deletion to the apply identity,
   and restrict deletion of accepted, submission, review and applied branches
   without a workflow bypass.
   Allow the apply identity to update the accepted branch, create applied
   records, update its review record and delete its active proposal. Use
   direct-push bypass for these operations. Keep each credential scoped to its
   environment.

GitHub environment approvals authorize the workflow run. The review record
identifies the operator who dispatched it. The model assumes reviewers trust the
protected default branch, the installed action, and the process controlling these
write credentials. If another actor can write accepted state or factory metadata,
that actor can bypass the workflow's checks. A local `factory review` records a
decision in local refs. To publish trusted decisions use the protected review job.

See GitHub's [environment configuration](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
and [branch ruleset configuration](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/creating-rulesets-for-a-repository).
