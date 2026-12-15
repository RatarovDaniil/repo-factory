"""Pure declaration validation and item transitions over repository snapshots."""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import json
import re
import tomllib
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath, PureWindowsPath

import yaml

from .changes import OPERATIONS, Edit, State, _apply_edit, load_change, replay, role_problem
from .generate import CONFTEST, derived_files, stub_files
from .model import OBJECT_NAME, ROLES, FactoryError, Field, Obj, Operation, Setting, parse_type, snake
from .validate import _import_problem, _imported_modules, _signature_problem

STATE = ".factory/state.json"
RULES = ".factory/kinds.json"
DRAFT = ".factory/proposal.yaml"
APPLICATION = "application"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LINK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
# An iteration reads "<count>-<digest>": the count is for people, the digest is what gets compared.
ITERATION = re.compile(r"([1-9][0-9]*)-([0-9a-f]{16})")
ARCHIVE = "changes/{id}.yaml"
# Files that compare a port with the code it came from. Any proposal may change them;
# they belong to no object and the project's own tests do not collect them.
FREE = ("equivalence/",)
MODES = {"100644", "100755"}
DEFAULT_RULES = {"objects": {APPLICATION: {}}, "relationships": {"uses": {
    "source": [APPLICATION], "target": [APPLICATION],
}}}

Blob = tuple[str, bytes]
Tree = dict[str, Blob]
Patch = dict[str, Blob | None]
Draft = dict


@dataclass
class Plan:
    tree: Tree
    draft: Draft
    changes: list[dict]
    authored: Patch
    _sql: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    # What still stops validation, when the plan was prepared for a working copy in progress.
    pending: tuple[str, ...] = ()


@dataclass(frozen=True)
class _MemoryFile:
    """The read-only file interface used by the legacy loader and signature check."""

    path: PurePosixPath
    content: bytes

    @property
    def name(self) -> str:
        return self.path.name

    def relative_to(self, root: PurePosixPath) -> PurePosixPath:
        return self.path.relative_to(root)

    def read_text(self) -> str:
        return self.content.decode("utf-8-sig")


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(node.value) != len(mapping):
            raise FactoryError(f"{DRAFT}: duplicate mapping key")
        return mapping


def _json(value) -> bytes:
    try:
        return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode()
    except (TypeError, ValueError, UnicodeError) as error:
        raise FactoryError(f"expected JSON-compatible values: {error}") from error


def _json_file(tree: Tree, path: str) -> dict:
    try:
        return _mapping(json.loads(tree[path][1]), path)
    except (ValueError, KeyError) as error:
        raise FactoryError(f"{path}: expected a JSON mapping: {error}") from error


def _mapping(value, label: str, *, required=(), optional=None) -> dict:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise FactoryError(f"{label}: expected a mapping with text keys")
    missing = set(required) - value.keys()
    if missing:
        raise FactoryError(f"{label}: missing {', '.join(sorted(missing))}")
    if optional is not None:
        unknown = value.keys() - set(required) - set(optional)
        if unknown:
            raise FactoryError(f"{label}: unknown keys {', '.join(sorted(unknown))}")
    return value


def _safe_path(path: str) -> bool:
    return (isinstance(path, str) and bool(path) and not re.search(r'[\\:<>|"*?\x00-\x1f]', path)
            and all(part not in {"", ".", ".."} and part.casefold() != ".git"
                    and not part.endswith((".", " ")) and not PureWindowsPath(part).is_reserved()
                    for part in path.split("/")))


def _check_tree(tree: Tree) -> None:
    names = {}
    for path, blob in tree.items():
        if not _safe_path(path):
            raise FactoryError(f"unsafe tree path {path!r}")
        if (not isinstance(blob, tuple) or len(blob) != 2 or not isinstance(blob[0], str) or blob[0] not in MODES
                or not isinstance(blob[1], bytes)):
            raise FactoryError(f"{path}: expected regular file mode and bytes")
        parts = path.split("/")
        for end in range(1, len(parts) + 1):
            name = "/".join(parts[:end])
            previous = names.setdefault(name.casefold(), name)
            if previous != name or (end < len(parts) and name in tree):
                raise FactoryError(f"{path}: conflicts with tree path {previous}")


def make_draft(id: str, base: str, replaces: str | None = None) -> Draft:
    draft = {"id": id, "base": base, "purpose": "", "objects": {}, "relationships": {}, "requires": {}}
    if replaces is not None:
        draft["replaces"] = replaces
    _check_draft(draft, complete=False)
    return draft


def draft_bytes(draft: Draft) -> bytes:
    _check_draft(draft, complete=False)
    return yaml.safe_dump(draft, sort_keys=False, allow_unicode=True).encode()


def archive(tree: Tree, draft: Draft) -> Tree:
    """Keep an accepted declaration on the accepted branch, so its history stays readable there."""
    path = ARCHIVE.format(id=draft["id"])
    if path in tree:
        raise FactoryError(f"{path}: proposal ID is already in accepted history")
    note = b"# Accepted proposal, written by `factory accept`. Do not edit.\n"
    return {**tree, path: ("100644", note + draft_bytes(draft))}


def read_draft(tree: Tree) -> Draft:
    try:
        draft = yaml.load(tree[DRAFT][1], Loader=_UniqueLoader)
    except (KeyError, yaml.YAMLError, UnicodeError) as error:
        raise FactoryError(f"{DRAFT}: expected a readable declaration: {error}") from error
    _check_draft(draft, complete=False)
    return draft


def _iteration(value, label: str, *, nullable=False) -> None:
    if not (nullable and value is None) and (not isinstance(value, str) or not ITERATION.fullmatch(value)):
        raise FactoryError(f"{label}: iteration must look like 3-0123456789abcdef, as shown by `factory catalog`"
                           + (", or be null" if nullable else ""))


def _count(iteration: str | None) -> int:
    return int(ITERATION.fullmatch(iteration).group(1)) if iteration is not None else 0


def _digest(iteration: str | None) -> str | None:
    return ITERATION.fullmatch(iteration).group(2) if iteration is not None else None


def _item_key(value: str) -> bool:
    category, sep, id = value.partition("/")
    return bool(sep and ((category == "object" and OBJECT_NAME.fullmatch(id))
                         or (category == "relationship" and LINK_ID.fullmatch(id) and _safe_path(id))))


def _check_draft(draft: Draft, *, complete: bool) -> None:
    _mapping(draft, DRAFT, required=("id", "base", "purpose", "objects", "relationships", "requires"),
             optional=("replaces",))
    _json(draft)
    if not isinstance(draft["id"], str) or not SLUG.fullmatch(draft["id"]):
        raise FactoryError(f"{DRAFT}: id must be a lowercase slug")
    for field in ("base", "replaces"):
        if field in draft and (not isinstance(draft[field], str) or not SHA.fullmatch(draft[field])):
            raise FactoryError(f"{DRAFT}: {field} must be a full Git commit ID")
    if not isinstance(draft["purpose"], str) or (complete and not draft["purpose"].strip()):
        raise FactoryError(f"{DRAFT}: purpose must describe why the proposal is needed")
    for section, category, extra in (
        ("objects", "object", ("kind", "operations", "fields", "files")),
        ("relationships", "relationship", ()),
    ):
        for id, edit in _mapping(draft[section], section).items():
            key = f"{category}/{id}"
            if not _item_key(key):
                raise FactoryError(f"{key}: invalid item identity")
            required = ("iteration", "intent") + (("value",) if category == "relationship" else ())
            _mapping(edit, key, required=required, optional=extra)
            _iteration(edit["iteration"], key, nullable=True)
            if not isinstance(edit["intent"], str) or (complete and not edit["intent"].strip()):
                raise FactoryError(f"{key}: intent must describe the change")
    for key, iteration in _mapping(draft["requires"], "requires").items():
        if not _item_key(key):
            raise FactoryError(f"requires {key}: invalid item key")
        _iteration(iteration, key)
    if complete and not (draft["objects"] or draft["relationships"]):
        raise FactoryError(f"{DRAFT}: declare at least one changed object or relationship")


def _app_fields(obj: Obj) -> dict:
    item = {"fields": [asdict(field) for field in obj.fields], "operations": [
        {"name": operation.name, "input": list(operation.input.items()), "output": operation.output}
        for operation in obj.operations
    ], "internal": obj.internal}
    # Recorded only when used, so objects that predate these features keep their state.
    if obj.role != "data":
        item["role"] = obj.role
    if obj.unique:
        item["unique"] = [list(names) for names in obj.unique]
    if obj.settings:
        item["settings"] = [asdict(setting) for setting in obj.settings]
    return item


def _applications(data: dict, *, labels: bool = True) -> dict[str, Obj]:
    """Application objects; `labels` keeps the full iteration as the version, otherwise only its count."""
    applications = {}
    for name, item in data["objects"].items():
        if item["kind"] != APPLICATION:
            continue
        role = item.get("role", "data")
        if role not in ROLES:
            raise FactoryError(f"{STATE} object/{name}: unknown role {role!r}")
        applications[name] = Obj(
            name, item["iteration"] if labels else _count(item["iteration"]),
            fields=[Field(**field) for field in item["fields"]],
            operations=[Operation(op["name"], dict(op["input"]), op["output"]) for op in item["operations"]],
            internal=item["internal"], role=role,
            unique=[list(names) for names in item.get("unique", [])],
            settings=[Setting(**setting) for setting in item.get("settings", [])],
        )
    for _, link in sorted(data["relationships"].items()):
        if link["kind"] == "uses" and link["source"] in applications:
            applications[link["source"]].uses.append(link["target"])
    return applications


def _read_state(tree: Tree) -> dict:
    data = _mapping(_json_file(tree, STATE), STATE,
                    required=("objects", "relationships", "migrations", "migration_digests"), optional=())
    if not isinstance(data["migrations"], list):
        raise FactoryError(f"{STATE}: migrations must be an ordered list")
    for field in ("objects", "relationships", "migration_digests"):
        _mapping(data[field], f"{STATE} {field}")
    return data


def _rules(tree: Tree) -> dict:
    raw = _mapping(_json_file(tree, RULES), RULES, optional=("objects", "relationships"))
    rules = {
        section: {**DEFAULT_RULES[section], **_mapping(raw.get(section, {}), section)}
        for section in DEFAULT_RULES
    }
    _mapping(rules["objects"][APPLICATION], f"{RULES} {APPLICATION}", optional=())
    for kind, spec in rules["relationships"].items():
        spec = _mapping(spec, f"{RULES} {kind}", required=("source", "target"), optional=(
            "attributes", "min_per_source", "max_per_source", "min_per_target", "max_per_target",
        ))
        for endpoint in ("source", "target"):
            kinds = spec[endpoint]
            minimum, maximum = spec.get(f"min_per_{endpoint}", 0), spec.get(f"max_per_{endpoint}")
            if (not isinstance(kinds, list) or not kinds
                    or any(not isinstance(value, str) or value not in rules["objects"] for value in kinds)
                    or (kind == "uses" and kinds != [APPLICATION])
                    or type(minimum) is not int or minimum < 0
                    or (maximum is not None and (type(maximum) is not int or maximum < minimum))):
                raise FactoryError(f"{RULES} {kind}: invalid {endpoint} kinds or cardinality")
    return rules


def _root(name: str) -> str:
    return f"objects/{snake(name)}/"


def _authored_paths(tree: Tree, name: str, item: dict) -> set[str]:
    root = _root(name)
    if item["kind"] != APPLICATION:
        return {path for path in tree if path.startswith(root)}
    return {path for path in tree if path.startswith(root) and (
        (tail := path.removeprefix(root)) not in {"object.yaml", "__init__.py", "operations/__init__.py", "tests/__init__.py"}
        and not tail.startswith("generated/")
    )}


def _fingerprint(key: str, item: dict, tree: Tree) -> str:
    record = {field: value for field, value in item.items() if field != "iteration"}
    files = []
    if key.startswith("object/"):
        for path in sorted(_authored_paths(tree, key.split("/", 1)[1], item)):
            mode, content = tree[path]
            files.append([path, mode, hashlib.sha256(content).hexdigest()])
    return hashlib.sha256(_json([key, record, files])).hexdigest()


def _version(key: str, item: dict, tree: Tree, count: int) -> str:
    """The iteration of an item state: the given count plus a digest of the state itself."""
    return f"{count}-{_fingerprint(key, item, tree)[:16]}"


def upgrade(tree: Tree) -> Tree:
    """Import legacy history and retain the accepted authored and SQL blobs."""
    _check_tree(tree)
    if STATE in tree:
        _read_state(tree)
        _rules(tree)
        return dict(tree)
    result = dict(tree)
    try:
        changes = [load_change(_MemoryFile(PurePosixPath(path), tree[path][1]), PurePosixPath("."))
                   for path in sorted(tree) if path.startswith("changes/") and path != "changes/.gitkeep"]
    except UnicodeError as error:
        raise FactoryError(f"legacy change file: {error}") from error
    for number, change in enumerate(changes, 1):
        if change.number != number or change.path.count("/") != 1:
            raise FactoryError(f"{change.path}: expected legacy change number {number:04d} in changes/")
    old = replay(changes)
    data = {"objects": {}, "relationships": {}, "migrations": list(old.migrations),
            "migration_digests": {}}
    for path, contents in derived_files(old).items():
        if changes:
            result.setdefault(path, ("100644", contents.encode()))
    data["migration_digests"] = {
        path: _blob_signature(("100644", contents.encode())) for path, contents in old.migrations.items()
    }
    for name, obj in old.objects.items():
        item = {"kind": APPLICATION, **_app_fields(obj)}
        item["iteration"] = _version(f"object/{name}", item, result, obj.version)
        data["objects"][name] = item
        for index, target in enumerate(obj.uses):
            id = f"legacy-{snake(name).replace('_', '-')}-{index:06d}-{snake(target).replace('_', '-')}"
            link = {"kind": "uses", "source": name, "target": target, "attributes": {}}
            link["iteration"] = _version(f"relationship/{id}", link, result, 1)
            data["relationships"][id] = link
    result.setdefault(RULES, ("100644", _json(DEFAULT_RULES)))
    result[STATE] = "100644", _json(data)
    # Generated files carry the imported iterations, so they are written afresh.
    for path, contents in derived_files(State(objects=_applications(data))).items() if old.objects else ():
        result[path] = "100644", contents.encode()
    if old.objects or old.migrations:
        result["conftest.py"] = _ordered_conftest()
    _rules(result)
    return result


def refresh(tree: Tree) -> Tree:
    """Rewrite every factory-written file of an accepted snapshot with this version of the factory.

    Item states and authored files stay as they are, so no iteration changes.
    """
    data = _read_state(tree)
    result = dict(tree)
    generated = _generated(data, tree)
    for path in tree:
        if re.fullmatch(r"objects/[^/]+/generated/.*", path) and path not in generated:
            del result[path]
    result.update(generated)
    return result


def catalog(tree: Tree) -> dict:
    data = _read_state(upgrade(tree))
    objects = {}
    for name, item in data["objects"].items():
        row = dict(item)
        if item["kind"] == APPLICATION:
            row["operations"] = [dict(operation, input=dict(operation["input"])) for operation in item["operations"]]
        objects[name] = dict(row, key=f"object/{name}", id=name)
    relationships = {id: dict(item, key=f"relationship/{id}", id=id) for id, item in data["relationships"].items()}
    return {"objects": objects, "relationships": relationships}


_OUTSIDE_FIXTURE = '''

class Outside:
    """Stand-ins for the objects that talk to other systems (`role: outside`).

    In a test every operation of such an object refuses to run until the test
    gives it an answer:

        outside.fake("telegram.send", 42)            # always answers 42
        outside.fake("telegram.send", lambda text: len(text))
        assert outside.calls == [("telegram.send", {"text": "hello"})]

    The tests of the outside object itself run its real code.
    """

    def __init__(self, monkeypatch, operations):
        self.calls = []
        self._monkeypatch = monkeypatch
        self._operations = operations
        for name in operations:
            self._replace(name, self._refuse(name))

    def fake(self, name, answer=None):
        if name not in self._operations:
            raise KeyError(f"{name} is not an operation of an outside object: {sorted(self._operations)}")
        parameters = self._operations[name]

        def stand_in(*args, **kwargs):
            given = dict(zip(parameters, args)) | kwargs
            self.calls.append((name, given))
            return answer(*args, **kwargs) if callable(answer) else answer

        self._replace(name, stand_in)

    def _refuse(self, name):
        def refuse(*args, **kwargs):
            raise AssertionError(f"{name} talks to another system; give it an answer first: outside.fake({name!r}, ...)")

        return refuse

    def _replace(self, name, function):
        folder, operation = name.split(".")
        self._monkeypatch.setattr(importlib.import_module(f"objects.{folder}"), operation, function)


@pytest.fixture(autouse=True)
def outside(request, monkeypatch):
    root = Path(__file__).parent
    manifest = json.loads((root / @@STATE@@).read_text(encoding="utf-8"))
    operations = {}
    for name, item in manifest["objects"].items():
        folder = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
        own_tests = (root / "objects" / folder / "tests") in Path(str(request.node.path)).parents
        if item.get("role") == "outside" and not own_tests:
            for operation in item["operations"]:
                operations[f"{folder}.{operation['name']}"] = [parameter for parameter, _ in operation["input"]]
    return Outside(monkeypatch, operations)
'''


def _ordered_conftest() -> Blob:
    content = CONFTEST.replace("import sqlite3", "import importlib\nimport json\nimport re\nimport sqlite3").replace(
        '    for migration in sorted((Path(__file__).parent / "migrations").glob("*.sql")):\n'
        '        conn.executescript(migration.read_text())',
        '    root = Path(__file__).parent\n'
        f'    manifest = json.loads((root / {STATE!r}).read_text(encoding="utf-8"))\n'
        '    for migration in manifest["migrations"]:\n'
        '        conn.executescript((root / migration).read_text(encoding="utf-8"))',
    ).replace("import pytest\n", "import pytest\n\ncollect_ignore = "
              f"{[prefix.rstrip('/') for prefix in FREE]!r}\n", 1
    ) + _OUTSIDE_FIXTURE.replace("@@STATE@@", repr(STATE))
    return "100644", content.encode()


def _file_allowed(path: str, root: str, patterns: list[str]) -> bool:
    if not path.startswith(root):
        return False
    parts = path.removeprefix(root).split("/")

    def matches(segments: list[str], start: int = 0) -> bool:
        if not segments:
            return start == len(parts)
        pattern, *remaining = segments
        if pattern == "**":
            return any(matches(remaining, index) for index in range(start, len(parts) + 1))
        return start < len(parts) and fnmatch.fnmatchcase(parts[start], pattern) and matches(remaining, start + 1)

    for pattern in patterns:
        if not isinstance(pattern, str) or not _safe_path(pattern.replace("*", "x").replace("?", "x")):
            raise FactoryError(f"{RULES}: invalid file pattern {pattern!r}")
        if matches(pattern.split("/")):
            return True
    return False


def _field_problems(values: dict, rules: dict, label: str):
    kinds = {"string": str, "int": int, "float": float, "number": (int, float), "bool": bool,
             "list": list, "mapping": dict}
    for name in sorted(values.keys() - rules.keys()):
        yield f"{label}: unexpected field {name!r}"
    for name, spec in rules.items():
        spec = _mapping(spec, f"{RULES} {label}.{name}", required=("type",), optional=("required", "values"))
        kind = spec["type"]
        if not isinstance(kind, str) or kind not in kinds or type(spec.get("required", False)) is not bool:
            raise FactoryError(f"{RULES} {label}.{name}: invalid field rule")
        choices = spec.get("values", [])
        if not isinstance(choices, list):
            raise FactoryError(f"{RULES} {label}.{name}: values must be a list")
        if name not in values:
            if spec.get("required"):
                yield f"{label}: required field {name!r} is missing"
            continue
        value = values[name]
        expected = kinds[kind]
        expected = expected if isinstance(expected, tuple) else (expected,)
        if type(value) not in expected:
            yield f"{label}.{name}: expected {kind}"
        elif "values" in spec and not any(type(value) is type(choice) and value == choice for choice in choices):
            yield f"{label}.{name}: value {value!r} is not allowed"


def _check_link(value: dict, key: str) -> dict:
    _mapping(value, key, required=("kind", "source", "target", "attributes"), optional=())
    if not isinstance(value["kind"], str) or not value["kind"]:
        raise FactoryError(f"{key}: relationship kind must be text")
    for endpoint in ("source", "target"):
        if not isinstance(value[endpoint], str) or not OBJECT_NAME.fullmatch(value[endpoint]):
            raise FactoryError(f"{key}: {endpoint} must be an object name")
    _mapping(value["attributes"], f"{key} attributes")
    return value


def _optional_internal_test(obj: Obj) -> str | None:
    return f"{obj.folder}/tests/internal_test.py" if obj.internal else None


def _problems(data: dict, tree: Tree, rules: dict) -> set[tuple[frozenset[str], str]]:
    problems = set()

    def report(message, *keys):
        problems.add((frozenset(keys), message))

    objects = data["objects"]
    owners = {}
    for name, item in objects.items():
        key, root = f"object/{name}", _root(name)
        if root in owners:
            report(f"{key}: shares ownership root {root} with {owners[root]}", key, owners[root])
        owners[root] = key
        if item["kind"] == APPLICATION:
            continue
        spec = rules["objects"].get(item["kind"])
        if spec is None:
            report(f"{key}: unknown object kind {item['kind']!r}", key)
            continue
        spec = _mapping(spec, f"{RULES} {item['kind']}", optional=("fields", "files"))
        for problem in _field_problems(item["fields"], _mapping(spec.get("fields", {}), "fields"), key):
            report(problem, key)
        patterns = spec.get("files", [])
        if not isinstance(patterns, list):
            raise FactoryError(f"{RULES} {item['kind']}: files must be a list of patterns")
        for path in _authored_paths(tree, name, item):
            if not _file_allowed(path, root, patterns):
                report(f"{key}: {path} is outside its editable file patterns", key)

    for id, item in data["relationships"].items():
        key = f"relationship/{id}"
        kind, source, target = item["kind"], item["source"], item["target"]
        endpoint_keys = (key, f"object/{source}", f"object/{target}")
        spec = rules["relationships"].get(kind)
        if spec is None:
            report(f"{key}: unknown relationship kind {kind!r}", *endpoint_keys)
            continue
        for endpoint, name in (("source", source), ("target", target)):
            if name not in objects:
                report(f"{key}: {endpoint} object/{name} does not exist", *endpoint_keys)
            elif objects[name]["kind"] not in spec[endpoint]:
                report(f"{key}: {endpoint} object/{name} has a disallowed kind", *endpoint_keys)
        for problem in _field_problems(item["attributes"], _mapping(spec.get("attributes", {}), "attributes"), key):
            report(problem, *endpoint_keys)
        if kind == "uses" and source == target:
            report(f"{key}: an application cannot use itself", *endpoint_keys)

    for kind, spec in rules["relationships"].items():
        for endpoint in ("source", "target"):
            kinds = spec[endpoint]
            minimum, maximum = spec.get(f"min_per_{endpoint}", 0), spec.get(f"max_per_{endpoint}")
            for name, item in objects.items():
                if item["kind"] not in kinds:
                    continue
                links = [f"relationship/{id}" for id, link in data["relationships"].items()
                         if link["kind"] == kind and link[endpoint] == name]
                if len(links) < minimum or (maximum is not None and len(links) > maximum):
                    key = f"object/{name}"
                    report(f"{key}: {kind} {endpoint} cardinality is {len(links)} (min {minimum}, max {maximum})",
                           key, *links)

    applications = _applications(data)
    try:
        settings = tomllib.loads(tree.get("factory.toml", ("100644", b""))[1].decode("utf-8-sig"))
        third_party = set(settings.get("allowed_imports", []))
        outside = frozenset(settings.get("outside_imports", []))
        outside_objects = frozenset(snake(name) for name, obj in applications.items() if obj.role == "outside")
    except (ValueError, TypeError) as error:
        raise FactoryError(f"factory.toml: {error}") from error
    generated = derived_files(State(objects=applications)) if applications else {}
    for name, obj in applications.items():
        key = f"object/{name}"
        for target in obj.uses:
            if target not in applications:
                report(f"{key} uses object/{target}, which is not an existing application", key, f"object/{target}")
            elif problem := role_problem(obj, applications[target]):
                report(f"{key}: {problem}", key, f"object/{target}")
        if len(set(obj.uses)) != len(obj.uses):
            report(f"{key}: duplicate uses relationship", key)
        types = [(field.type, "field", field.name) for field in obj.fields]
        for operation in obj.operations:
            types.extend((type_, "input", f"{operation.name}({argument})") for argument, type_ in operation.input.items())
            types.append((operation.output, "output", f"{operation.name} output"))
        for type_, role, label in types:
            parsed_type = parse_type(type_, role=role)
            target = parsed_type.target
            if target is not None and target not in {name, *obj.uses}:
                report(f"{key}.{label} refers to object/{target} without a uses relationship", key, f"object/{target}")
            elif target in applications and not applications[target].stored:
                report(f"{key}.{label}: object/{target} is a {applications[target].role} object and has no records "
                       f"to refer to or return", key, f"object/{target}")
        authored = _authored_paths(tree, name, objects[name])
        expected = stub_files(State(objects={name: obj}))
        permitted = set(expected)
        if optional := _optional_internal_test(obj):
            permitted.add(optional)
        for path in authored.difference(permitted):
            report(f"{path}: unexpected authored file", key)
        for path in expected.keys() - authored:
            report(f"{path}: missing required authored file", key)
        for path in tree:
            if path.startswith(obj.folder + "/generated/") and path not in generated:
                report(f"{path}: unexpected generated file", key)
        used = {snake(target): target for target in obj.uses}
        operations = {f"{obj.folder}/operations/{op.name}.py": op for op in obj.operations}
        for path in authored.intersection(permitted):
            try:
                file = _MemoryFile(PurePosixPath(path), tree[path][1])
                parsed = ast.parse(file.read_text())
            except (SyntaxError, UnicodeError, ValueError) as error:
                report(f"{path}: invalid Python: {error}", key)
                continue
            if path in operations:
                op = operations[path]
                if problem := _signature_problem(file, op.name, list(op.input), obj.takes_db):
                    report(f"{path}: {problem}", key)
            package = path.split("/")[:-1]
            for node in ast.walk(parsed):
                for module in _imported_modules(node, package):
                    if problem := _import_problem(module, obj, snake(name), used, third_party, "tests" in package, outside, outside_objects):
                        report(f"{path}:{node.lineno}: {problem}", key)
    return problems


def _check_start(data: dict, key: str, expected: int | None) -> None:
    category, id = key.split("/", 1)
    item = data["objects" if category == "object" else "relationships"].get(id)
    actual = item["iteration"] if item is not None else None
    if actual != expected:
        raise FactoryError(f"{key}: expected iteration {expected}, found {actual}")


def _ops(edit: dict, key: str) -> list[tuple[str, object]]:
    raw = edit.get("operations", [])
    if not isinstance(raw, list):
        raise FactoryError(f"{key}: operations must be a list")
    result = []
    for row in raw:
        if not isinstance(row, dict) or len(row) != 1:
            raise FactoryError(f"{key}: each operation must contain one action")
        (name, args), = row.items()
        if name not in OPERATIONS:
            raise FactoryError(f"{key}: unknown operation {name!r}")
        result.append((name, {} if args is None else args))
    return result


def _generic_patch(candidate: Tree, base: Tree, name: str, edit: dict, spec: dict, removing: bool) -> Patch:
    key, root = f"object/{name}", _root(name)
    changes = _mapping(edit.get("files", {}), f"{key} files")
    if removing and any(value is not None for value in changes.values()):
        raise FactoryError(f"{key}: removal cannot write authored files")
    patch: Patch = {path: None for path in base if path.startswith(root)} if removing else {}
    patterns = spec.get("files", [])
    if not isinstance(patterns, list):
        raise FactoryError(f"{RULES} {key}: files must be a list of patterns")
    for path, entry in changes.items():
        if not _safe_path(path) or not _file_allowed(path, root, patterns):
            raise FactoryError(f"{key}: {path} is outside its editable file patterns")
        blob = candidate.get(path)
        if entry is not None:
            _mapping(entry, path, required=("mode", "sha256"), optional=())
            if blob is None or entry != _blob_signature(blob):
                raise FactoryError(f"{key}: {path} mode or sha256 digest differs from the declaration")
        elif blob is not None and not removing:
            raise FactoryError(f"{key}: {path} must be removed as declared")
        if (blob if entry is not None else None) == base.get(path):
            raise FactoryError(f"{key}: {path} declares no file change")
        patch[path] = blob if entry is not None else None
    return patch


def _blob_signature(blob: Blob) -> dict:
    return {"mode": blob[0], "sha256": hashlib.sha256(blob[1]).hexdigest()}


def _generated(data: dict, tree: Tree) -> Tree:
    migrations = {}
    for path in data["migrations"]:
        if (not _safe_path(path) or not re.fullmatch(r"migrations/[^/]+\.sql", path)
                or path in migrations or path not in tree):
            raise FactoryError(f"{STATE}: invalid or missing migration {path!r}")
        if _blob_signature(tree[path]) != data["migration_digests"].get(path):
            raise FactoryError(f"{path}: mode or content differs from the migration manifest")
        migrations[path] = tree[path]
    if data["migration_digests"].keys() != migrations.keys():
        raise FactoryError(f"{STATE}: migration digests differ from the ordered migration list")
    applications = _applications(data)
    if not applications and not migrations:
        return {STATE: ("100644", _json(data))}
    generated = {path: ("100644", value.encode()) for path, value in derived_files(State(objects=applications)).items()}
    generated["conftest.py"] = _ordered_conftest()
    generated[STATE] = "100644", _json(data)
    generated.update(migrations)
    return generated


def _with_patch(tree: Tree, patch: Patch) -> Tree:
    return {path: value for path, value in (tree | patch).items() if value is not None}


def _different(before: Tree, after: Tree) -> set[str]:
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


def _transition(base: Tree, candidate: Tree, draft: Draft, *, strict: bool = True) -> Plan:
    _check_draft(draft, complete=True)
    _check_tree(candidate)
    target = upgrade(base)
    target.pop(DRAFT, None)
    previous = _read_state(target)
    data = deepcopy(previous)
    rules = _rules(target)
    for key, iteration in draft["requires"].items():
        _check_start(previous, key, iteration)

    edits = {}
    affected = set()
    for id, edit in draft["relationships"].items():
        key = f"relationship/{id}"
        _check_start(previous, key, edit["iteration"])
        edits[key] = edit
        affected.add(key)
        old = data["relationships"].get(id)
        value = edit["value"]
        if value is None:
            if old is None:
                raise FactoryError(f"{key}: relationship does not exist to remove")
            del data["relationships"][id]
        else:
            value = _check_link(value, key)
            data["relationships"][id] = dict(value, iteration=_version(key, value, target, _count(edit["iteration"]) + 1))
        for link in (old, value):
            if link is not None:
                affected.update(f"object/{link[end]}" for end in ("source", "target"))

    interpreter = State(objects=_applications(previous, labels=False))
    handwritten: Patch = {}
    owned_edits: dict[str, set[str]] = {}
    allowed_paths = set()
    sql = {}
    check_uses = {}
    for name, edit in draft["objects"].items():
        key = f"object/{name}"
        _check_start(previous, key, edit["iteration"])
        edits[key] = edit
        affected.add(key)
        old = data["objects"].get(name)
        kind = edit.get("kind", old["kind"] if old is not None else APPLICATION)
        if not isinstance(kind, str) or kind not in rules["objects"]:
            raise FactoryError(f"{key}: unknown object kind {kind!r}")
        if old is not None and kind != old["kind"]:
            raise FactoryError(f"{key}: cannot change an existing object's kind")

        if kind != APPLICATION:
            if "operations" in edit:
                raise FactoryError(f"{key}: operations are available only for application objects")
            fields = edit.get("fields", old["fields"] if old is not None else {})
            removing = fields is None
            if removing:
                if old is None:
                    raise FactoryError(f"{key}: object does not exist to remove")
                del data["objects"][name]
            else:
                data["objects"][name] = {"kind": kind, "fields": _mapping(fields, f"{key} fields"), "iteration": 0}
            spec = _mapping(rules["objects"][kind], f"{RULES} {kind}", optional=("fields", "files"))
            patch = _generic_patch(candidate, target, name, edit, spec, removing)
        else:
            if "fields" in edit or "files" in edit:
                raise FactoryError(f"{key}: application objects declare edits through operations")
            operations = _ops(edit, key)
            if not operations:
                raise FactoryError(f"{key}: declare at least one operation")
            statements: list[str] = []
            allowed: set[str] = set()
            removed: set[str] = set()
            try:
                _apply_edit(interpreter, Edit(name, _count(old["iteration"]) if old else 0, operations),
                            statements, allowed, removed, extended=True)
            except (FactoryError, TypeError, ValueError, KeyError) as error:
                raise FactoryError(f"{key}: {error}") from error
            sql[key] = tuple(statements)
            if (obj := interpreter.objects.get(name)) is None:
                del data["objects"][name]
                patch = {path: None for path in _authored_paths(target, name, old)}
            else:
                data["objects"][name] = {"kind": kind, "iteration": 0, **_app_fields(obj)}
                if any(action in {"add_uses", "remove_uses"} for action, _ in operations):
                    check_uses[name] = set(obj.uses)
                stubs = stub_files(State(objects={name: obj}, notes=interpreter.notes))
                optional = _optional_internal_test(obj)
                patch = {}
                for path in allowed:
                    if path in candidate and (path in stubs or path == optional):
                        patch[path] = candidate[path]
                    elif path in stubs and path not in target:
                        patch[path] = "100644", stubs[path].encode()
                    else:
                        patch[path] = None
        owned_edits[key] = set(patch)
        allowed_paths.update(patch)
        handwritten.update(patch)

    for name, obj in _applications(data).items():
        if name in check_uses and set(obj.uses) != check_uses[name]:
            raise FactoryError(f"object/{name}: add_uses and remove_uses require matching typed uses relationship edits")

    free = {path: candidate.get(path) for path in _different(base, candidate) if path.startswith(FREE)}
    allowed_paths.update(free)
    handwritten.update(free)

    result = _with_patch(target, handwritten)
    for name, edit in draft["objects"].items():
        if (item := data["objects"].get(name)) is not None:
            item["iteration"] = _version(f"object/{name}", item, result, _count(edit["iteration"]) + 1)
    migration = f"migrations/{draft['id']}.sql"
    statements = [line for lines in sql.values() for line in lines]
    if statements:
        if migration in target:
            raise FactoryError(f"{migration}: proposal migration ID is already in accepted history")
        data["migrations"].append(migration)
        contents = f"-- GENERATED by factory from proposal {draft['id']}. Do not edit by hand.\n"
        result[migration] = "100644", (contents + "\n".join(statements) + "\n").encode()
        data["migration_digests"][migration] = _blob_signature(result[migration])

    before_generated = _generated(previous, target)
    after_generated = _generated(data, result)
    active_roots = tuple(_root(key.split("/", 1)[1]) for key in affected if key.startswith("object/"))
    derived_patch: Patch = {
        path: after_generated.get(path) for path in before_generated.keys() | after_generated.keys()
        if before_generated.get(path) != after_generated.get(path) or path.startswith(active_roots)
    }
    result = _with_patch(result, derived_patch)
    _check_tree(result)

    for path in sorted(_different(base, candidate)):
        if path in {DRAFT, STATE} or path in allowed_paths or path in derived_patch:
            continue
        if target.get(path) != candidate.get(path):
            raise FactoryError(f"{path}: changed outside the declaration's editable or generated scope")

    existing = _problems(previous, target, rules)
    problems = _problems(data, result, rules)
    failures = sorted(message for keys, message in problems if keys & affected or (keys, message) not in existing)
    if failures and strict:
        raise FactoryError("\n".join(failures))
    pending = list(failures)

    authored = {path: value for path, value in handwritten.items() if value != target.get(path)}
    changed = _different(target, result)
    changes = []
    for key, edit in edits.items():
        category, id = key.split("/", 1)
        section = "objects" if category == "object" else "relationships"
        item = data[section].get(id)
        after = item["iteration"] if item is not None else None
        if after == edit["iteration"] or (after is not None and _digest(after) == _digest(edit["iteration"])):
            if strict:
                raise FactoryError(f"{key}: the declared edit does not change item state")
            pending.append(f"{key}: the declared edit does not change item state yet")
        paths = owned_edits.get(key, set()).intersection(changed)
        if category == "object":
            paths.update(path for path in changed if path.startswith(_root(id)))
            if sql.get(key):
                paths.add(migration)
        else:
            old = previous[section].get(id)
            for link in (old, item):
                if link is not None and link["kind"] == "uses":
                    paths.update(path for path in changed if path in derived_patch and path.startswith(_root(link["source"])))
        changes.append(dict(key=key, before=edit["iteration"], after=after, files=sorted(paths), intent=edit["intent"]))
    return Plan(result, deepcopy(draft), changes, authored, sql, tuple(pending))


def prepare(base: Tree, candidate: Tree, draft: Draft, *, strict: bool = True) -> Plan:
    """Compile an editable candidate and generate its declared outputs.

    With `strict=False` the generated files are produced even while authored code is
    unfinished; what is still wrong is listed in the plan's `pending`.
    """
    return _transition(base, candidate, draft, strict=strict)


def validate(base: Tree, candidate: Tree, draft: Draft) -> Plan:
    """Verify submitted bytes match the complete declaration and projection."""
    if DRAFT in candidate and (candidate[DRAFT][0] != "100644" or read_draft(candidate) != draft):
        raise FactoryError(f"{DRAFT}: submitted declaration differs from the declaration being validated")
    plan = _transition(base, candidate, draft)
    actual = {path: blob for path, blob in candidate.items() if path != DRAFT}
    if differences := sorted(_different(actual, plan.tree)):
        raise FactoryError("submitted files differ from the declared result: " + ", ".join(differences))
    return plan


def combine(target: Tree, approved: Plan, selected: set[str] | None = None) -> Plan:
    """Apply exact reviewed item states to the current accepted snapshot."""
    reviewed = {row["key"]: row for row in approved.changes}
    if selected is None:
        selected = set(reviewed)
    if not selected or (unknown := selected.difference(reviewed)):
        raise FactoryError("select approved item keys" if not selected else f"unknown selected items: {', '.join(sorted(unknown))}")
    draft = deepcopy(approved.draft)
    paths = set()
    for section, category in (("objects", "object"), ("relationships", "relationship")):
        draft[section] = {id: edit for id, edit in draft[section].items() if f"{category}/{id}" in selected}
        for id in draft[section]:
            paths.update(reviewed[f"{category}/{id}"]["files"])
    patch = {path: value for path, value in approved.authored.items() if path in paths or path.startswith(FREE)}
    plan = _transition(target, _with_patch(target, patch), draft)
    for row in plan.changes:
        key = row["key"]
        if row["after"] != reviewed[key]["after"] or plan._sql.get(key) != approved._sql.get(key):
            raise FactoryError(f"{key}: combined result differs from the reviewed item state or SQL")
    if plan.authored != patch:
        raise FactoryError("combined result differs from the reviewed authored file edits")
    return plan


def validate_snapshot(tree: Tree) -> None:
    """Check a complete accepted snapshot without a proposal delta."""
    target = upgrade(tree)
    data = _read_state(target)
    for category, section in (("object", "objects"), ("relationship", "relationships")):
        for id, item in data[section].items():
            key = f"{category}/{id}"
            _iteration(item.get("iteration"), f"{STATE} {key}")
            if item["iteration"] != _version(key, item, target, _count(item["iteration"])):
                raise FactoryError(f"{key}: saved iteration differs from the current item state")
    for path, expected in _generated(data, target).items():
        if target.get(path) != expected:
            raise FactoryError(f"{path}: differs from the saved model projection")
    for path in target:
        if path.startswith("migrations/") and path not in {*data["migrations"], "migrations/.gitkeep"}:
            raise FactoryError(f"{path}: absent from the migration manifest")
    if problems := sorted(message for _, message in _problems(data, target, _rules(target))):
        raise FactoryError("\n".join(problems))
