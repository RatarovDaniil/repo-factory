# sticker-board

Sticker Board has two application objects, Board and Sticker. The accepted
catalog shows their iterations and the relationship that allows Sticker to use
Board. Run `factory catalog` here to inspect that state, or
`factory catalog --connection Board` to see the items linked to Board.

The three declarations under `changes/` are this project's legacy history.
Their original SQLite migrations remain in accepted order after the upgrade.
New work starts with `factory new-change NAME` in a standalone checkout of the
project.
