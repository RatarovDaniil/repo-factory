"""`factory validate`: the checks every pull request must pass."""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .changes import CHANGE_FILE, State
from .model import OUTSIDE_MODULES, FactoryError, Obj, snake
from .project import Settings, build, changed_paths, check_version, find_base, load_settings, stray_files

DERIVED_LOCATION = re.compile(
    r"^objects/(__init__\.py|[^/]+/(object\.yaml|__init__\.py|generated/.*|"
    r"operations/__init__\.py|tests/__init__\.py))$"
)
SKIP_DIRS = {"objects", "node_modules"}


@dataclass
class Check:
    name: str
    status: str = "ok"  # ok, FAIL or skip
    messages: list[str] = field(default_factory=list)

    def fail(self, message: str) -> None:
        self.status = "FAIL"
        self.messages.append(message)


def validate(root: Path, base: str | None = None, confine: bool = True, tests: bool = True) -> list[Check]:
    checks = []

    changes = Check("changes")
    checks.append(changes)
    try:
        settings = load_settings(root)
        check_version(settings)
        state, derived = build(root)
    except FactoryError as error:
        changes.fail(str(error))
        for name in ("derived", "structure", "imports", "confined", "tests"):
            checks.append(Check(name, "skip", ["not run: fix the change files first"]))
        return checks
    changes.messages.append(f"{len(state.hand_paths)} change file(s), {len(state.objects)} object(s)")

    checks.append(_check_derived(root, state, derived))
    checks.append(_check_structure(root, state))
    checks.append(_check_imports(root, state, settings))
    checks.append(_check_confined(root, state, base) if confine else Check("confined", "skip", ["turned off"]))
    blocking = any(check.status == "FAIL" for check in checks[1:4])
    if not tests:
        checks.append(Check("tests", "skip", ["turned off"]))
    elif blocking:
        checks.append(Check("tests", "skip", ["not run: fix the checks above first"]))
    else:
        checks.append(_check_tests(root))
    return checks


# ---------------------------------------------------------------- derived


def _check_derived(root: Path, state: State, derived: dict[str, str]) -> Check:
    check = Check("derived")
    for rel, content in derived.items():
        path = root / rel
        if not path.is_file():
            check.fail(f"{rel}: missing; run `factory apply`")
        elif path.read_text() != content:
            check.fail(f"{rel}: differs from what the change files produce; run `factory apply`")
    for rel in stray_files(root, state, derived):
        check.fail(f"{rel}: is in a factory-owned folder but not produced by any change; run `factory apply`")
    return check


# ---------------------------------------------------------------- structure


def _check_structure(root: Path, state: State) -> Check:
    check = Check("structure")

    for entry in sorted(root.iterdir()):
        if entry.name.startswith(".") or entry.name in SKIP_DIRS or (entry / "pyvenv.cfg").exists():
            continue
        paths = [entry] if entry.is_file() else entry.rglob("*.py")
        for path in paths:
            rel = path.relative_to(root).as_posix()
            if path.suffix == ".py" and rel != "conftest.py":
                check.fail(f"{rel}: code must live inside an object under objects/")

    folders = {snake(obj.name): obj for obj in state.objects.values()}
    objects_dir = root / "objects"
    if objects_dir.is_dir():
        for entry in sorted(objects_dir.iterdir()):
            if entry.name not in folders and entry.name not in ("__init__.py", "__pycache__"):
                check.fail(f"objects/{entry.name}: no change file created this object")

    for folder, obj in folders.items():
        base = objects_dir / folder
        expected = {"object.yaml", "__init__.py", "operations/__init__.py", "tests/__init__.py"}
        expected |= {"generated/__init__.py", "generated/model.py", "generated/store.py"}
        for operation in obj.operations:
            expected |= {f"operations/{operation.name}.py", f"tests/{operation.name}_test.py"}
        if obj.internal:
            expected |= {"internal.py", "tests/internal_test.py"}
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                rel = path.relative_to(base).as_posix()
                if path.is_file() and "__pycache__" not in path.parts and rel not in expected:
                    check.fail(
                        f"{obj.folder}/{rel}: unexpected file; an object holds one file per "
                        f"operation, one test file per operation, and optionally internal.py"
                    )
        for operation in obj.operations:
            code = base / "operations" / f"{operation.name}.py"
            test = base / "tests" / f"{operation.name}_test.py"
            if not code.is_file():
                check.fail(f"{obj.folder}/operations/{operation.name}.py: missing; run `factory apply`")
            else:
                problem = _signature_problem(code, operation.name, list(operation.input))
                if problem:
                    check.fail(f"{obj.folder}/operations/{operation.name}.py: {problem}")
            if not test.is_file():
                check.fail(f"{obj.folder}/tests/{operation.name}_test.py: missing; every operation needs tests")
        if obj.internal and not (base / "internal.py").is_file():
            check.fail(f"{obj.folder}/internal.py: missing; run `factory apply`")
    return check


def _signature_problem(path: Path, name: str, inputs: list[str], db: bool = True) -> str | None:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as error:
        return f"syntax error on line {error.lineno}"
    function = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name), None)
    if function is None:
        return f"must define a function called `{name}`"
    args = function.args
    actual = [a.arg for a in [*args.posonlyargs, *args.args]]
    first = ["db"] if db else []
    rest = actual[len(first):]
    if args.vararg or args.kwarg or args.kwonlyargs or sorted(rest) != sorted(inputs) or actual[:len(first)] != first:
        wanted = ", ".join([*first, *inputs])
        return f"`{name}` must take exactly ({wanted}) as object.yaml says, but takes ({', '.join(actual)})"
    return None


# ---------------------------------------------------------------- imports


def _check_imports(root: Path, state: State, settings: Settings) -> Check:
    check = Check("imports")
    allowed_third_party = set(settings.allowed_imports)
    for obj in state.objects.values():
        own = snake(obj.name)
        used = {snake(name): name for name in obj.uses}
        base = root / obj.folder
        hand_written = [base / "internal.py", *sorted(base.glob("operations/*.py")), *sorted(base.glob("tests/*.py"))]
        for path in hand_written:
            if not path.is_file() or path.name == "__init__.py":
                continue
            rel = path.relative_to(root).as_posix()
            try:
                tree = ast.parse(path.read_text())
            except SyntaxError as error:
                check.fail(f"{rel}: syntax error on line {error.lineno}")
                continue
            package = rel.split("/")[:-1]
            is_test = "tests" in package
            for node in ast.walk(tree):
                for module in _imported_modules(node, package):
                    problem = _import_problem(module, obj, own, used, allowed_third_party, is_test)
                    if problem:
                        check.fail(f"{rel}:{node.lineno}: {problem}")
    return check


def _imported_modules(node: ast.AST, package: list[str]) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    if node.level:
        parts = package[: len(package) - (node.level - 1)]
        module = ".".join(parts + ([node.module] if node.module else []))
    else:
        module = node.module or ""
    if module == "objects" or re.fullmatch(r"objects\.[^.]+", module):
        # `from objects import board` / `from objects.board import internal`: the names decide
        return [f"{module}.{alias.name}" for alias in node.names]
    return [module]


def _import_problem(
    module: str, obj: Obj, own: str, used: dict, third_party: set, is_test: bool,
    outside: frozenset = frozenset(), outside_objects: frozenset = frozenset(),
) -> str | None:
    parts = module.split(".")
    if parts[0] == "objects":
        if len(parts) == 1:
            return "import a specific object, e.g. `from objects import board`"
        target = parts[1]
        if target == own:
            return None
        if target not in used:
            return (
                f"imports object `{target}`, but {obj.name} does not use it; "
                f"declare it with `- add_uses: ...` in a change file"
            )
        if len(parts) > 2 and target in outside_objects:
            return (
                f"imports from inside `{target}`, which talks to another system; write "
                f"`from objects import {target}` and call `{target}.{parts[2]}(...)`, so tests can replace it"
            )
        if len(parts) > 2 and parts[2] in ("generated", "operations", "internal", "tests"):
            return (
                f"reaches inside `{target}`; other objects are used only through their "
                f"public interface: `from objects import {target}`"
            )
        return None
    if not parts[0]:
        return "imports from outside objects/"
    reaches_out = parts[0] in OUTSIDE_MODULES or parts[0] in outside
    if reaches_out and obj.role != "outside":
        return (
            f"imports `{parts[0]}`, which talks to another system; only an object with "
            f"`role: outside` may do that, and {obj.name} is a {obj.role} object"
        )
    if reaches_out or parts[0] in sys.stdlib_module_names or parts[0] in third_party or (is_test and parts[0] == "pytest"):
        return None
    return f"imports `{parts[0]}`, which is not in `allowed_imports` in factory.toml"


# ---------------------------------------------------------------- confined


def _check_confined(root: Path, state: State, requested_base: str | None) -> Check:
    check = Check("confined")
    try:
        base = find_base(root, requested_base)
    except FactoryError as error:
        check.fail(str(error))
        return check
    if base is None:
        check.status = "skip"
        check.messages.append("no base commit to compare with (pass --base <ref>)")
        return check

    changed = changed_paths(root, base)
    new_changes = []
    for path, status in sorted(changed.items()):
        if path.startswith("changes/") and CHANGE_FILE.match(path.removeprefix("changes/")):
            if status == "A":
                new_changes.append(int(path.removeprefix("changes/")[:4]))
            else:
                check.fail(
                    f"{path}: merged change files are history and cannot be edited or deleted; "
                    f"write a new change file instead"
                )
    allowed = set().union(*(state.hand_paths.get(number, set()) for number in new_changes))
    removed = set().union(*(state.removed_folders.get(number, set()) for number in new_changes))

    for path in sorted(changed):
        if not path.startswith("objects/") or "__pycache__" in path:
            continue
        if DERIVED_LOCATION.match(path) or path in allowed or any(path.startswith(p) for p in removed):
            continue
        check.fail(f"{path}: changed, but no new change file declares it. {_hint(path)}")
    check.messages.insert(0, f"{len(changed)} changed path(s), {len(new_changes)} new change file(s)")
    return check


def _hint(path: str) -> str:
    match = re.fullmatch(r"objects/([^/]+)/(?:operations/(\w+)\.py|tests/(\w+)_test\.py|internal\.py)", path)
    if not match:
        return "Only files of declared operations may change."
    operation = match.group(2) or match.group(3)
    if operation and operation != "internal":
        return f"Add `- change_operation: {{ name: {operation}, note: ... }}` for this object to your change file."
    return "Add `- change_internal: { note: ... }` for this object to your change file."


# ---------------------------------------------------------------- tests


def _check_tests(root: Path) -> Check:
    check = Check("tests")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--rootdir", str(root), "-p", "no:cacheprovider", str(root)],
        cwd=root,
        capture_output=True,
        text=True,
    )
    output = (result.stdout + result.stderr).strip().splitlines()
    if result.returncode == 5:  # no tests collected
        check.messages.append("no tests yet")
    elif result.returncode != 0:
        check.fail("pytest failed:")
        check.messages.extend(output[-40:])
    elif output:
        check.messages.append(output[-1])
    return check
