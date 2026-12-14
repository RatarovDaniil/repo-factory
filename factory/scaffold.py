"""`factory new-repo` and `factory new-change`."""

from __future__ import annotations

import re
from pathlib import Path

from . import __version__
from .changes import OPERATIONS, load_changes, replay
from .git_store import Repository
from .hosted import RELEASE, workflows
from .model import FactoryError
from .project import apply, git
from .proposal_state import STATE, refresh, upgrade

ACTION = "RatarovDaniil/repo-factory"
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

WORKFLOW = f"""name: validate
on:
  pull_request:
  push:
    branches: [main]
jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: {ACTION}@v{__version__}
"""

RULES = f"""## The rules

1. **Everything is an object.** All code lives in `objects/<name>/`. An object has
   fields (what it stores) and operations (what you can do with it).
2. **`changes/` is the source of truth.** Every change to the project starts as one
   file in `changes/`. It lists the objects it relies on (`fix`) and the objects
   it edits (`change`). Merged change files are never edited.
3. **The factory writes the shape.** `object.yaml`, `generated/`, `migrations/`,
   `conftest.py` and the `__init__.py` files are produced by `factory apply`.
   Never edit them by hand.
4. **You write the behaviour.** One file per operation in `operations/<name>.py`,
   with its tests in `tests/<name>_test.py`. You may only touch the files of
   operations your change file declares.
5. **Objects talk through their public interface.** `from objects import board`,
   then `board.get(db, id)`, and only for objects listed under `uses`.

## Working on a change

```
factory new-change sticker-due-date   # new branch + changes/NNNN-sticker-due-date.yaml
# fill in the change file
factory apply                         # writes the shape, creates stubs for new operations
# write the operation bodies and their tests
factory validate                      # the same checks CI runs
```

Operations you can use in a change file: {", ".join(OPERATIONS)}.
Full reference: https://github.com/{ACTION}/blob/v{__version__}/docs/rules.md
"""


def template(name: str) -> dict[str, str]:
    return {
        "factory.toml": f'factory_version = "{__version__}"\n\n'
        "# Third-party packages that operations may import.\nallowed_imports = []\n"
        "# Packages that talk to other systems. Only objects with `role: outside` may import them.\n"
        "outside_imports = []\n",
        ".gitignore": ".venv/\n__pycache__/\n.pytest_cache/\n",
        ".github/workflows/validate.yml": WORKFLOW,
        "changes/.gitkeep": "",
        "README.md": f"# {name}\n\nAn object-driven repository built with "
        f"[repo-factory](https://github.com/{ACTION}).\n\n{RULES}",
        "CLAUDE.md": f"# How to work in this repository\n\nThis repository follows the repo-factory "
        f"structure. Follow the rules below exactly; `factory validate` enforces them and "
        f"its error messages say what to fix.\n\n{RULES}\n"
        "## When validation fails\n\n"
        "- `derived`: run `factory apply`; never hand-edit generated files.\n"
        "- `confined`: you touched a file your change file does not declare. Declare it "
        "(`change_operation`, `change_internal`) or revert the edit.\n"
        "- `imports`: add `add_uses` to the change file, or import through the public interface.\n"
        "- A bug in merged behaviour is fixed with a new change file, never by editing an old one.\n",
    }


def new_repo(path: Path) -> list[str]:
    if path.exists() and any(path.iterdir()):
        raise FactoryError(f"{path} already exists and is not empty")
    path.mkdir(parents=True, exist_ok=True)
    for rel, content in template(path.resolve().name).items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    apply(path)
    done = [f"created {path}"]
    if git(path, "init", "-b", "main") is not None:
        done.append("initialised git on branch main")
    return done


PROPOSAL_GUIDE = """# Object repository workflow

Start a branch with `factory new-change NAME`. Fill in the declaration, generate
its expected files with `factory apply`, and commit the resulting source. Use
`factory validate` for the working copy and `factory submit` to capture a revision.

Use `factory proposals`, `factory inspect REVISION`, and `factory catalog` to
inspect pending work and the source it describes. Review and application are
separate decisions on an exact revision. For hosted approval and publication,
configure the generated workflows as described in the
[workflow reference](https://github.com/RatarovDaniil/repo-factory/blob/main/docs/rules.md).
"""

EXACT_FILES = (
    "\n# Factory compares exact file bytes across checkouts.\n"
    ".factory/** -text\n"
    "objects/** -text\n"
    "migrations/** -text\n"
    "conftest.py -text\n"
)


def upgrade_project(path: Path, *, initial: bool = False, action_ref: str = RELEASE) -> None:
    repo = Repository(path)
    previous = repo.worktree()
    if STATE in previous:
        if repo.run("status", "--porcelain", "--untracked-files=normal", "--", str(path.resolve())).strip():
            raise FactoryError("commit or set aside edits before upgrading accepted source")
        candidate = refresh(previous)
        mode, settings = candidate["factory.toml"]
        candidate["factory.toml"] = mode, re.sub(
            rb'(?m)^factory_version\s*=.*$', f'factory_version = "{__version__}"'.encode(), settings, count=1)
        for file in workflows(action_ref):
            if file in candidate:
                mode, text = candidate[file]
                candidate[file] = mode, re.sub(
                    rb"(/repo-factory@)v\d+\.\d+\.\d+", rb"\g<1>" + action_ref.encode(), text)
        repo.write(candidate, previous)
        return
    if initial:
        source = previous
    else:
        if repo.run("status", "--porcelain", "--untracked-files=normal", "--", str(path.resolve())).strip():
            raise FactoryError("commit or set aside edits before upgrading accepted source")
        # Use the accepted Git bytes, even when the legacy checkout has CRLF conversion.
        source = repo.tree("HEAD")
    candidate = upgrade(source)
    attrs_path = ".gitattributes"
    attrs_mode, attrs = candidate.get(attrs_path, ("100644", b""))
    candidate[attrs_path] = attrs_mode, attrs.rstrip(b"\n") + EXACT_FILES.encode()
    for file, text in workflows(action_ref).items():
        old = source.get(file)
        if old is not None and old[1].decode("utf-8").replace("\r\n", "\n") != WORKFLOW:
            raise FactoryError(f"upgrade would replace a custom workflow at {file}")
        candidate[file] = "100644", text.encode()
    legacy = template(path.resolve().name)
    for file in ("README.md", "CLAUDE.md"):
        old = source.get(file)
        if initial or (old and old[1].decode("utf-8").replace("\r\n", "\n") == legacy[file]):
            candidate[file] = "100644", PROPOSAL_GUIDE.encode()
    repo.write(candidate, previous)


def new_change(root: Path, slug: str, branch: bool = True) -> list[str]:
    if not SLUG.match(slug):
        raise FactoryError(f"change name {slug!r} must be lower-case words joined by dashes")
    changes = load_changes(root)
    state = replay(changes)
    number = len(changes) + 1
    rel = f"changes/{number:04d}-{slug}.yaml"

    fix = "".join(f"  - {obj.name}@{obj.version}\n" for obj in state.objects.values())
    example = next(iter(state.objects.values()), None)
    example_key = f"{example.name}@{example.version}" if example else "Sticker@0"
    first_op = "add_field: { name: due_date, type: optional(date) }" if example else "add_object: {}"
    content = (
        f"name: {slug}\n"
        'why: ""   # one sentence: why is this change needed?\n\n'
        "# Objects this change relies on staying exactly as they are.\n"
        "# Move the ones you edit down into `change`; delete the ones you do not rely on.\n"
        + (f"fix:\n{fix}" if fix else "fix: []\n")
        + "\n# Objects this change edits, for example:\n"
        f"#   {example_key}:\n"
        f"#     - {first_op}\n"
        '#     - add_operation: { name: create, input: { title: string }, output: Sticker, note: "..." }\n'
        '#     - change_operation: { name: move, note: "what is different now" }\n'
        f"# Operations: {', '.join(OPERATIONS)}\n"
        "change: {}\n"
    )
    (root / "changes").mkdir(exist_ok=True)
    (root / rel).write_text(content)
    done = [f"wrote {rel}"]
    if branch and git(root, "rev-parse", "--git-dir") is not None:
        name = f"change/{number:04d}-{slug}"
        if git(root, "switch", "-c", name) is not None:
            done.append(f"switched to new branch {name}")
        else:
            done.append(f"could not create branch {name}; create it yourself")
    return done
