# repo-factory

Repo Factory tracks code objects and relationships in Git. Each item has its own
iteration. A proposal declares its purpose, the items it changes, and any item
iterations it explicitly depends on. Validation compares the declared change
with the actual files and generated results.

## Install

```sh
python -m pip install git+https://github.com/RatarovDaniil/repo-factory.git@v0.3.2
```

Create a project with `factory new-repo my-project`, or run `factory upgrade` in
a clean legacy project. Commit the initial or upgraded project to its accepted
branch before starting a proposal. Legacy migration paths and their order are
preserved by the upgrade.

## Prepare a proposal

```sh
factory new-change add-sticker
```

Fill in the purpose and the object or relationship edits in
`.factory/proposal.yaml`. Each edit has an intent and a starting iteration, or a
null iteration for a new item. An iteration looks like `3-9f2c41d07ab35e18`;
`factory catalog` lists the current ones. Add only the iteration requirements the proposal
relies on to `requires`.

Run `factory apply` to prepare the working copy. Edit any handwritten files
covered by the declaration, then run `factory apply` and `factory validate`
before committing. Managed application objects retain the Python and SQLite
generation and validation rules.

## Inspect, review and apply

Use `factory catalog` to inspect accepted or submitted item states,
`factory proposals` to list pending revisions, and `factory inspect REVISION` to
see a revision's purpose, per-item edits, pins, and source diff. The same
revision can be opened in a separate working copy with `factory checkout`.

Push the proposal branch and open a pull request. The generated PR workflow
validates its exact commit. The protected review workflow records decisions
on that commit and the separate apply operation checks the current item
iterations and pins before publishing. See the [GitHub setup and command
reference](docs/rules.md) for permissions and local use.

To move existing code into a project, follow [Porting existing code](docs/porting.md):
it sorts code into object roles by a fixed table and proves the result with a
side-by-side check against the original.

The [Sticker Board project](examples/sticker-board) shows an accepted project
with Python operations and SQLite migrations.

## Develop the factory

```sh
python -m pip install -e .
python -m pytest -q
```
