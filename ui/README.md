# Factory graph

A read-only view of one factory project. Objects are cards, relationships are arrows, and each
pending proposal can be laid over the accepted state to see what it would change. Source code is
left out on purpose: the view is about objects, not code.

```
cd ui
npm install
npm run data -- ../path/to/project    # writes public/data.json using the factory command
npm run dev                           # open the address it prints
```

`npm run data -- <project-dir>` runs `factory catalog`, `factory proposals` and `factory inspect`
in that project. Add `--remote origin` to read proposals published on the remote. Set
`FACTORY=/path/to/factory` if the command is not on your `PATH`. Run it again to refresh.

- **Accepted** shows what is on the accepted branch. Projects with more than six objects start
  with closed cards; tick "Show fields and operations on every card" to open them.
- **A proposal** highlights what it adds, changes and removes, and opens those cards. The panel
  on the right gives its purpose, the intent of each change, and whether main has moved on.
- While a proposal is selected, every other proposal is marked **independent** (both can be
  accepted, in any order) or **overlaps** (they change the same item, or one relies on an item
  the other changes).
- Click a card or an arrow for details. Open `?proposal=<name>` to link straight to a proposal.
