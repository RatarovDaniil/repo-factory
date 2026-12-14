"""Change files: loading them and replaying them into the current object model.

The folder `changes/` is the source of truth. Everything else that the factory
writes (object.yaml, generated code, migrations) is derived by replaying every
change file in order, starting from an empty project.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from datetime import date, datetime

from .model import (
    HEADER,
    OBJECT_NAME,
    RESERVED_NAMES,
    SNAKE_NAME,
    MAY_USE,
    ROLES,
    FactoryError,
    Field,
    Obj,
    Operation,
    Setting,
    Type,
    parse_type,
    snake,
    sql_type,
)

CHANGE_FILE = re.compile(r"^(\d{4})-([a-z0-9]+(?:-[a-z0-9]+)*)\.yaml$")
VERSIONED = re.compile(r"^([A-Z][A-Za-z0-9]*)@(\d+)$")

OPERATIONS = (
    "add_object",
    "remove_object",
    "add_field",
    "remove_field",
    "add_operation",
    "change_operation",
    "remove_operation",
    "add_uses",
    "remove_uses",
    "change_internal",
    "add_unique",
    "remove_unique",
    "add_setting",
    "change_setting",
    "remove_setting",
)
# Declared only in the proposal format; numbered change files predate them.
EXTENDED = {"add_unique", "remove_unique", "add_setting", "change_setting", "remove_setting"}


@dataclass
class Edit:
    object: str
    version: int
    ops: list[tuple[str, object]]


@dataclass
class Change:
    number: int
    slug: str
    path: str  # relative to the project root
    why: str
    fix: list[tuple[str, int]]
    edits: list[Edit]


@dataclass
class State:
    """The project after replaying change files."""

    objects: dict[str, Obj] = field(default_factory=dict)
    migrations: dict[str, str] = field(default_factory=dict)  # path -> SQL
    notes: dict[tuple[str, str], str] = field(default_factory=dict)  # (object, operation) -> note
    removed_objects: set[str] = field(default_factory=set)
    removed_operations: set[tuple[str, str]] = field(default_factory=set)
    # per change number: hand-written paths the change may touch, object folders it removed
    hand_paths: dict[int, set[str]] = field(default_factory=dict)
    removed_folders: dict[int, set[str]] = field(default_factory=dict)


# ---------------------------------------------------------------- loading


def load_change(path: Path, root: Path) -> Change:
    rel = path.relative_to(root).as_posix()

    def fail(message: str):
        raise FactoryError(f"{rel}: {message}")

    match = CHANGE_FILE.match(path.name)
    if not match:
        fail("file name must look like 0007-short-name.yaml")
    number, slug = int(match.group(1)), match.group(2)
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as error:
        fail(f"is not valid YAML: {error}")
    if not isinstance(data, dict):
        fail("must be a mapping with the keys name, why, fix, change")
    unknown = set(data) - {"name", "why", "fix", "change"}
    if unknown:
        fail(f"unknown key(s) {sorted(unknown)}; allowed: name, why, fix, change")
    if data.get("name") != slug:
        fail(f"`name` must be {slug!r}, the same as in the file name")
    why = data.get("why")
    if not isinstance(why, str) or not why.strip():
        fail("`why` must say in one sentence why the change is needed")

    fix = []
    for entry in data.get("fix") or []:
        versioned = VERSIONED.match(entry) if isinstance(entry, str) else None
        if not versioned:
            fail(f"fix entry {entry!r} must look like Board@4")
        fix.append((versioned.group(1), int(versioned.group(2))))
    if len({name for name, _ in fix}) != len(fix):
        fail("an object is listed twice under fix")

    body = data.get("change")
    if not isinstance(body, dict) or not body:
        fail("`change` must list at least one object, e.g. `Sticker@7:`")
    edits = []
    for key, ops in body.items():
        versioned = VERSIONED.match(key) if isinstance(key, str) else None
        if not versioned:
            fail(f"change key {key!r} must look like Sticker@7 (Sticker@0 for a new object)")
        if not isinstance(ops, list) or not ops:
            fail(f"{key} must have a list of operations")
        parsed = []
        for op in ops:
            if not isinstance(op, dict) or len(op) != 1:
                fail(f"{key}: each entry must be one operation, e.g. `- add_field: {{...}}`")
            (op_name, args), = op.items()
            if op_name not in OPERATIONS:
                fail(f"{key}: unknown operation {op_name!r}; known: {', '.join(OPERATIONS)}")
            parsed.append((op_name, {} if args is None else args))
        edits.append(Edit(versioned.group(1), int(versioned.group(2)), parsed))
    if len({edit.object for edit in edits}) != len(edits):
        fail("an object is listed twice under change")
    return Change(number, slug, rel, why.strip(), fix, edits)


def load_changes(root: Path) -> list[Change]:
    folder = root / "changes"
    changes = []
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if path.name == ".gitkeep":
                continue
            changes.append(load_change(path, root))
    for expected, change in enumerate(changes, start=1):
        if change.number != expected:
            raise FactoryError(
                f"{change.path}: change files must be numbered without gaps or duplicates; "
                f"expected number {expected:04d} here"
            )
    return changes


# ---------------------------------------------------------------- replay


def replay(changes: list[Change]) -> State:
    state = State()
    for change in changes:
        _apply_change(state, change)
    return state


def _apply_change(state: State, change: Change) -> None:
    def fail(message: str):
        raise FactoryError(f"{change.path}: {message}")

    edited = {edit.object for edit in change.edits}
    for name, version in change.fix:
        if name in edited:
            fail(f"{name} is under both fix and change")
        obj = state.objects.get(name)
        if obj is None:
            fail(f"fix: {name} does not exist")
        if obj.version != version:
            fail(f"fix: {name}@{version} is stale, {name} is now at version {obj.version}")

    sql: list[str] = []
    hand: set[str] = set()
    removed: set[str] = set()
    for edit in change.edits:
        try:
            _apply_edit(state, edit, sql, hand, removed)
        except FactoryError as error:
            fail(f"{edit.object}@{edit.version}: {error}")
    try:
        _check_consistency(state.objects)
    except FactoryError as error:
        fail(str(error))

    state.hand_paths[change.number] = hand
    state.removed_folders[change.number] = removed
    if sql:
        name = f"migrations/{change.number:04d}_{change.slug.replace('-', '_')}.sql"
        header = f"-- GENERATED by factory from {change.path}. Do not edit by hand.\n"
        state.migrations[name] = header + "\n".join(sql) + "\n"


def _args(op: str, args, required: tuple = (), optional: tuple = ()) -> dict:
    if not isinstance(args, dict):
        raise FactoryError(f"{op} needs a mapping, e.g. `{op}: {{ ... }}`")
    missing = [key for key in required if key not in args]
    if missing:
        raise FactoryError(f"{op} is missing {missing}")
    unknown = set(args) - set(required) - set(optional)
    if unknown:
        raise FactoryError(f"{op} has unknown key(s) {sorted(unknown)}")
    return args


def _name(value, what: str) -> str:
    if not isinstance(value, str) or not SNAKE_NAME.match(value):
        raise FactoryError(f"{what} name {value!r} must be snake_case")
    if value in RESERVED_NAMES:
        raise FactoryError(f"{what} name {value!r} is reserved")
    return value


def _note(args: dict, op: str) -> str:
    note = args.get("note")
    if not isinstance(note, str) or not note.strip():
        raise FactoryError(f"{op} needs a `note` that says what the behaviour is")
    return note.strip()


def _inputs(raw, op: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise FactoryError(f"{op}: inputs must be a mapping of name to type")
    result = {}
    for name, type_text in raw.items():
        if name != "id":
            _name(name, "input")
        parse_type(type_text, role="input")
        result[name] = str(type_text).replace(" ", "")
    return result


def _field_names(args, op: str, obj: Obj) -> list[str]:
    names = [args] if isinstance(args, str) else args
    if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
        raise FactoryError(f"{op} needs a field name or a list of them, e.g. `{op}: [board, title]`")
    if len(set(names)) != len(names):
        raise FactoryError(f"{op}: a field is listed twice")
    for name in names:
        existing = obj.field(name)
        if existing is None:
            raise FactoryError(f"{op}: there is no field {name!r}")
        type_ = parse_type(existing.type, role="field")
        if type_.many or type_.base == "json":
            raise FactoryError(f"{op}: {name} is a list or json field and cannot be part of a unique set")
    return names


def _check_value(type_: Type, value, what: str) -> None:
    """A default written in a declaration must fit its type."""
    def fits(base: str, item) -> bool:
        if base == "choice":
            return item in type_.choices
        if base in ("date", "datetime"):
            try:
                (date if base == "date" else datetime).fromisoformat(str(item))
            except ValueError:
                return False
            return True
        expected = {"string": str, "int": int, "float": (int, float), "bool": bool, "json": dict}.get(base)
        if expected is None or (isinstance(item, bool) and base in ("int", "float")):
            return False
        return isinstance(item, expected)

    if type_.many:
        good = isinstance(value, list) and all(fits(type_.base, item) for item in value)
    else:
        good = fits(type_.base, value)
    if not good:
        raise FactoryError(f"{what}: default {value!r} does not fit its type")


def _apply_edit(
    state: State, edit: Edit, sql: list[str], hand: set[str], removed: set[str], *, extended: bool = False
) -> None:
    obj = state.objects.get(edit.object)
    current = obj.version if obj else 0
    op_names = [name for name, _ in edit.ops]
    if obj is None and edit.version != 0:
        raise FactoryError(f"does not exist; write {edit.object}@0 and start with add_object")
    if edit.version != current:
        raise FactoryError(f"is stale, {edit.object} is now at version {current}")
    if obj is None and op_names[0] != "add_object":
        raise FactoryError("a new object must start with add_object")
    if "add_object" in op_names[1:] or (obj is not None and "add_object" in op_names):
        raise FactoryError("add_object is only allowed first, on an object that does not exist")
    if "remove_object" in op_names and len(op_names) > 1:
        raise FactoryError("remove_object must be the only operation on the object")

    created = False
    alters: list[str] = []
    for op, args in edit.ops:
        if op == "add_object":
            role = _args(op, args, optional=("role",)).get("role", "data")
            if role not in ROLES:
                raise FactoryError(f"add_object: role must be one of {', '.join(ROLES)}")
            if not OBJECT_NAME.match(edit.object):
                raise FactoryError("object names must be PascalCase")
            if role != "data" and not extended:
                raise FactoryError("object roles need the proposal format; run `factory upgrade`")
            obj = state.objects[edit.object] = Obj(edit.object, role=role)
            created = True
            continue
        if op in EXTENDED and not extended:
            raise FactoryError(f"{op} needs the proposal format; run `factory upgrade`")

        folder, table = obj.folder, snake(obj.name)

        if op == "remove_object":
            args = _args(op, args, optional=("drops_data",))
            if args.get("drops_data") is not True:
                raise FactoryError("remove_object deletes data; confirm with `drops_data: true`")
            del state.objects[edit.object]
            state.removed_objects.add(edit.object)
            removed.add(folder + "/")
            if obj.stored:
                sql.append(f'DROP TABLE "{table}";')
            return

        if op == "add_uses":
            if not isinstance(args, str) or not OBJECT_NAME.match(args):
                raise FactoryError("add_uses needs an object name, e.g. `add_uses: Board`")
            if args == obj.name or args in obj.uses:
                raise FactoryError(f"already uses {args}")
            obj.uses.append(args)

        elif op == "remove_uses":
            if not isinstance(args, str) or args not in obj.uses:
                raise FactoryError(f"remove_uses: {obj.name} does not use {args!r}")
            obj.uses.remove(args)

        elif op == "add_field":
            args = _args(op, args, required=("name", "type"), optional=("default",))
            name = _name(args["name"], "field")
            if not obj.stored:
                raise FactoryError(f"a {obj.role} object stores nothing and cannot have fields")
            if obj.field(name):
                raise FactoryError(f"field {name} already exists")
            type_ = parse_type(args["type"], role="field")
            new = Field(name, str(args["type"]).replace(" ", ""))
            if args.get("default") is not None:
                _check_value(type_, args["default"], f"field {name}")
            if not created:
                if type_.base == "ref" and not type_.optional:
                    raise FactoryError(
                        f"field {name}: a ref added to an existing object must be "
                        f"optional(ref({type_.target})), because existing records have no value"
                    )
                if not type_.optional and "default" not in args:
                    raise FactoryError(
                        f"field {name}: existing records need a value; add `default: ...` "
                        f"or make the type optional({new.type})"
                    )
                alters.append(f'ALTER TABLE "{table}" ADD COLUMN {_column(new, args.get("default"))};')
            obj.fields.append(new)

        elif op == "remove_field":
            args = _args(op, args, required=("name",), optional=("drops_data",))
            existing = obj.field(args["name"])
            if not existing:
                raise FactoryError(f"remove_field: there is no field {args['name']!r}")
            if args.get("drops_data") is not True:
                raise FactoryError("remove_field deletes data; confirm with `drops_data: true`")
            if any(existing.name in names for names in obj.unique):
                raise FactoryError(f"remove_field: {existing.name} is part of a unique set; remove_unique first")
            obj.fields.remove(existing)
            if not created:
                if parse_type(existing.type, role="field").base == "ref":
                    alters.extend(_rebuild_table(obj))
                else:
                    alters.append(f'ALTER TABLE "{table}" DROP COLUMN "{existing.name}";')

        elif op == "add_operation":
            args = _args(op, args, required=("name", "output", "note"), optional=("input",))
            name = _name(args["name"], "operation")
            if name == "internal":
                raise FactoryError("operation name 'internal' is reserved")
            if obj.operation(name):
                raise FactoryError(f"operation {name} already exists")
            parse_type(args["output"], role="output")
            obj.operations.append(
                Operation(name, _inputs(args.get("input") or {}, op), str(args["output"]).replace(" ", ""))
            )
            state.notes[(obj.name, name)] = _note(args, op)
            state.removed_operations.discard((obj.name, name))
            hand.update(_operation_paths(folder, name))

        elif op == "change_operation":
            args = _args(op, args, required=("name", "note"), optional=("add_input", "remove_input", "output"))
            operation = obj.operation(args["name"])
            if not operation:
                raise FactoryError(f"change_operation: there is no operation {args['name']!r}")
            for name in args.get("remove_input") or []:
                if name not in operation.input:
                    raise FactoryError(f"change_operation {operation.name}: there is no input {name!r}")
                del operation.input[name]
            for name, type_text in _inputs(args.get("add_input") or {}, op).items():
                if name in operation.input:
                    raise FactoryError(f"change_operation {operation.name}: input {name} already exists")
                operation.input[name] = type_text
            if "output" in args:
                parse_type(args["output"], role="output")
                operation.output = str(args["output"]).replace(" ", "")
            state.notes[(obj.name, operation.name)] = _note(args, op)
            hand.update(_operation_paths(folder, operation.name))

        elif op == "remove_operation":
            args = _args(op, args, required=("name",))
            operation = obj.operation(args["name"])
            if not operation:
                raise FactoryError(f"remove_operation: there is no operation {args['name']!r}")
            obj.operations.remove(operation)
            state.removed_operations.add((obj.name, operation.name))
            hand.update(_operation_paths(folder, operation.name))

        elif op == "add_unique":
            names = _field_names(args, op, obj)
            if sorted(names) in [sorted(existing) for existing in obj.unique]:
                raise FactoryError(f"add_unique: {names} is already unique")
            obj.unique.append(names)
            if not created:
                alters.append(_unique_index(table, names))

        elif op == "remove_unique":
            names = [args] if isinstance(args, str) else args
            match = next((existing for existing in obj.unique if isinstance(names, list) and sorted(existing) == sorted(names)), None)
            if match is None:
                raise FactoryError(f"remove_unique: {names!r} is not a unique set of {obj.name}")
            obj.unique.remove(match)
            alters.append(f'DROP INDEX "{_index_name(table, match)}";')

        elif op == "add_setting":
            args = _args(op, args, required=("name", "type"), optional=("default",))
            name = _name(args["name"], "setting")
            if obj.setting(name):
                raise FactoryError(f"setting {name} already exists")
            type_ = parse_type(args["type"], role="setting")
            if type_.optional or type_.base in ("json", "date", "datetime"):
                raise FactoryError(f"setting {name}: use string, int, float, bool, one_of(...) or a list of them")
            if args.get("default") is not None:
                _check_value(type_, args["default"], f"setting {name}")
            obj.settings.append(Setting(name, str(args["type"]).replace(" ", ""), args.get("default")))

        elif op == "change_setting":
            args = _args(op, args, required=("name", "default"))
            setting = obj.setting(args["name"])
            if not setting:
                raise FactoryError(f"change_setting: there is no setting {args['name']!r}")
            if args["default"] is not None:
                _check_value(parse_type(setting.type, role="setting"), args["default"], f"setting {setting.name}")
            setting.default = args["default"]

        elif op == "remove_setting":
            args = _args(op, args, required=("name",))
            setting = obj.setting(args["name"])
            if not setting:
                raise FactoryError(f"remove_setting: there is no setting {args['name']!r}")
            obj.settings.remove(setting)

        elif op == "change_internal":
            _note(_args(op, args, required=("note",)), op)
            obj.internal = True
            hand.update({f"{folder}/internal.py", f"{folder}/tests/internal_test.py"})

    if created:
        if obj.stored:
            sql.extend(_create_table(obj, snake(obj.name)))
            sql.extend(_unique_index(snake(obj.name), names) for names in obj.unique)
    else:
        sql.extend(alters)
    obj.version = current + 1


def _operation_paths(folder: str, name: str) -> set[str]:
    return {f"{folder}/operations/{name}.py", f"{folder}/tests/{name}_test.py"}


def _check_consistency(objects: dict[str, Obj]) -> None:
    for obj in objects.values():
        for used in obj.uses:
            if used not in objects:
                raise FactoryError(f"{obj.name} uses {used}, which does not exist")
            if problem := role_problem(obj, objects[used]):
                raise FactoryError(problem)
        known = {obj.name, *obj.uses}

        def check(type_text: str, role: str, where: str):
            target = parse_type(type_text, role=role).target
            if target and target not in known:
                raise FactoryError(
                    f"{where} refers to {target}, but {obj.name} does not use it; "
                    f"add `- add_uses: {target}`"
                )

        for f in obj.fields:
            check(f.type, "field", f"{obj.name}.{f.name}")
        for operation in obj.operations:
            for name, type_text in operation.input.items():
                check(type_text, "input", f"{obj.name}.{operation.name}({name})")
            check(operation.output, "output", f"{obj.name}.{operation.name} output")


# ---------------------------------------------------------------- SQL


def role_problem(obj: Obj, used: Obj) -> str | None:
    """Why `obj` may not use `used`, judged by their roles."""
    if used.role in MAY_USE[obj.role]:
        return None
    return (
        f"{obj.name} is a {obj.role} object and may only use "
        f"{', '.join(sorted(MAY_USE[obj.role]))} objects; {used.name} is a {used.role} object"
    )


def _index_name(table: str, names: list[str]) -> str:
    return f"{table}__{'__'.join(names)}__unique"


def _unique_index(table: str, names: list[str]) -> str:
    columns = ", ".join(f'"{name}"' for name in names)
    return f'CREATE UNIQUE INDEX "{_index_name(table, names)}" ON "{table}" ({columns});'


def _literal(value) -> str:
    if isinstance(value, (list, dict)):
        return "'" + json.dumps(value, separators=(",", ":"), sort_keys=True).replace("'", "''") + "'"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _column(field_: Field, default=None) -> str:
    type_ = parse_type(field_.type, role="field")
    parts = [f'"{field_.name}"', sql_type(type_)]
    if not type_.optional:
        parts.append("NOT NULL")
    if default is not None:
        parts.append(f"DEFAULT {_literal(default)}")
    if type_.base == "choice":
        values = ", ".join(_literal(value) for value in type_.choices)
        parts.append(f'CHECK ("{field_.name}" IN ({values}))')
    if type_.base == "ref":
        parts.append(f'REFERENCES "{snake(type_.target)}"("id")')
    return " ".join(parts)


def _create_table(obj: Obj, table: str) -> list[str]:
    columns = ['"id" INTEGER PRIMARY KEY', *(_column(f) for f in obj.fields)]
    return [f'CREATE TABLE "{table}" (\n  ' + ",\n  ".join(columns) + "\n);"]


def _rebuild_table(obj: Obj) -> list[str]:
    """SQLite cannot drop a column that is a foreign key, so copy the table without it."""
    table = snake(obj.name)
    columns = ", ".join(f'"{name}"' for name in ["id", *(f.name for f in obj.fields)])
    return [
        "PRAGMA foreign_keys = OFF;",
        *_create_table(obj, f"{table}__new"),
        f'INSERT INTO "{table}__new" ({columns}) SELECT {columns} FROM "{table}";',
        f'DROP TABLE "{table}";',
        f'ALTER TABLE "{table}__new" RENAME TO "{table}";',
        *(_unique_index(table, names) for names in obj.unique),
        "PRAGMA foreign_keys = ON;",
    ]


__all__ = ["CHANGE_FILE", "OPERATIONS", "Change", "Edit", "State", "load_changes", "replay", "HEADER"]
