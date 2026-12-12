# Factory graph

A view of one factory project for reviewing structure, not code. Objects are cards, relationships
are arrows, and each pending proposal can be laid over the accepted state to see what it would
change. Source diffs are left out on purpose.

```
cd ui
npm install
npm run app -- ../path/to/project     # live: reads the project on each load, records reviews
```

or, for a read-only snapshot that can be built and hosted as static files:

```
npm run data -- ../path/to/project    # writes public/data.json
npm run dev                           # or: npm run build
```

Both run the `factory` command in that project (`catalog`, `proposals`, `inspect`, `checkout`),
and run each snapshot's tests, which executes the project's and each proposal's code on your
machine. Settings, as environment variables:

| Variable | Meaning | Default |
|---|---|---|
| `FACTORY` | the factory executable | `factory` on your `PATH` |
| `PYTHON` | a Python that has pytest | the one next to `FACTORY`, else `python3` |
| `ACCEPTED` | the accepted branch | `main` |
| `NO_TESTS=1` | do not run tests | tests run |
| `REVIEWER` | name recorded with decisions (`npm run app`) | the project's `git config user.name` |

`npm run data` also accepts `--remote origin` to read proposals published on the remote.

## What you see

- **Accepted** shows what is on the accepted branch. Projects with more than six objects start
  with closed cards; tick "Show fields and operations on every card" to open them.
- **A proposal** highlights what it adds, changes and removes, and opens those cards. The panel
  on the right gives its purpose, the intent of each change, and whether main has moved on.
- **Test evidence**: each operation has a dot. Green means its tests pass, red means some fail,
  a hollow dot means there are no tests or they are still the generated stub. A proposal lists
  the operations it adds or changes that lack passing tests.
- **Against other proposals**: while a proposal is selected, every other one is marked
  *independent* (both can be accepted, in any order) or *overlaps* (they change the same item,
  or one relies on an item the other changes).
- Click a card or an arrow for details. Open `?proposal=<name>` to link straight to a proposal.

## Reviewing

With `npm run app`, the proposal panel has Approve and Deny buttons for the whole proposal and
for each item. They run `factory review` in the project, so decisions land in its local Git
refs, exactly as from the command line. They are not published to the remote, and they are not
the protected review described in `docs/rules.md`; anyone with the project on disk can record
them. Accepting stays a separate, deliberate step: `factory accept <revision>`.

The server listens on this machine only and refuses requests that come from other sites.
