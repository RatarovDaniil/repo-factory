"""Object roles, the list / one_of / json / datetime types, unique sets and settings."""

import subprocess
import sys

import pytest

from factory import proposal_state as proposals
from factory.model import FactoryError, parse_type


def _blob(content):
    return "100644", content.encode()


def _draft(id, **objects):
    draft = proposals.make_draft(id, "a" * 40)
    draft["purpose"] = "Change the model."
    for name, (iteration, operations) in objects.items():
        draft["objects"][name] = {"iteration": iteration, "intent": f"Change {name}.", "operations": operations}
    return draft


def _uses(draft, source, target):
    draft["relationships"][f"{source.lower()}-uses-{target.lower()}"] = {
        "iteration": None, "intent": "Needs it.",
        "value": {"kind": "uses", "source": source, "target": target, "attributes": {}},
    }


def _operation(name, output="none", **inputs):
    return {"add_operation": {"name": name, "input": inputs, "output": output, "note": f"Does {name}."}}


def _project():
    """Telegram (outside), Pool (rules), Incident (data) and Breaker (flow), with working code and tests."""
    base = proposals.upgrade({"factory.toml": _blob('factory_version = "0"\nallowed_imports = []\n')})
    draft = _draft(
        "start",
        Telegram=(None, [{"add_object": {"role": "outside"}}, _operation("send", "int", text="string")]),
        Pool=(None, [
            {"add_object": {"role": "rules"}},
            {"add_setting": {"name": "expected_replicas", "type": "int", "default": 4}},
            _operation("all_busy", "bool", running="list(int)"),
        ]),
        Incident=(None, [
            {"add_object": None},
            {"add_field": {"name": "incident_key", "type": "string"}},
            {"add_field": {"name": "state", "type": "one_of(queued,frozen)"}},
            {"add_field": {"name": "job_ids", "type": "list(string)"}},
            {"add_field": {"name": "details", "type": "optional(json)"}},
            {"add_field": {"name": "opened_at", "type": "datetime"}},
            {"add_unique": "incident_key"},
            _operation("open", "Incident", incident_key="string", at="datetime"),
            _operation("freeze", "optional(Incident)", id="id", job_ids="list(string)"),
        ]),
        Breaker=(None, [
            {"add_object": {"role": "flow"}}, {"add_uses": "Incident"}, {"add_uses": "Telegram"}, {"add_uses": "Pool"},
            _operation("receive", "int", incident_key="string", at="datetime"),
        ]),
    )
    for target in ("Incident", "Telegram", "Pool"):
        _uses(draft, "Breaker", target)
    stubs = proposals.prepare(base, base, draft).tree
    code = {
        "objects/telegram/operations/send.py": (
            "import urllib.request\n\n\n"
            "def send(text: str) -> int:\n"
            "    return int(urllib.request.urlopen('https://example.invalid/' + text).read())\n"
        ),
        "objects/telegram/tests/send_test.py": (
            "import io\nimport urllib.request\n\nfrom objects import telegram\n\n\n"
            "def test_send_runs_the_real_code_in_its_own_tests(monkeypatch):\n"
            "    monkeypatch.setattr(urllib.request, 'urlopen', lambda url: io.BytesIO(b'7'))\n"
            "    assert telegram.send('hello') == 7\n"
        ),
        "objects/pool/operations/all_busy.py": (
            "from ..generated.settings import settings\n\n\n"
            "def all_busy(running: list[int]) -> bool:\n"
            "    return sum(running) == settings().expected_replicas\n"
        ),
        "objects/pool/tests/all_busy_test.py": (
            "import pytest\n\nfrom objects import pool\n\n\n"
            "def test_default_and_environment(monkeypatch):\n"
            "    assert pool.all_busy([3, 1]) and not pool.all_busy([3])\n"
            "    monkeypatch.setenv('POOL_EXPECTED_REPLICAS', '3')\n"
            "    assert pool.all_busy([3])\n"
            "    monkeypatch.setenv('POOL_EXPECTED_REPLICAS', 'many')\n"
            "    with pytest.raises(RuntimeError, match='POOL_EXPECTED_REPLICAS'):\n"
            "        pool.all_busy([3])\n"
        ),
        "objects/incident/operations/open.py": (
            "import sqlite3\nfrom datetime import datetime\n\n"
            "from ..generated import store\nfrom ..generated.model import Incident\n\n\n"
            "def open(db: sqlite3.Connection, incident_key: str, at: datetime) -> Incident:\n"
            "    try:\n"
            "        return store.insert(db, incident_key=incident_key, state='queued', job_ids=[], opened_at=at)\n"
            "    except sqlite3.IntegrityError:\n"
            "        return store.find(db, incident_key=incident_key)[0]\n"
        ),
        "objects/incident/tests/open_test.py": (
            "import sqlite3\nfrom datetime import datetime, timezone\n\nimport pytest\n\n"
            "from objects import incident\nfrom objects.incident.generated import store\n\n"
            "AT = datetime(2026, 10, 2, 10, 0, tzinfo=timezone.utc)\n\n\n"
            "def test_open_once(db):\n"
            "    first = incident.open(db, 'inc-1', AT)\n"
            "    assert incident.open(db, 'inc-1', AT) == first\n"
            "    assert (first.state, first.job_ids, first.opened_at, first.details) == ('queued', [], AT, None)\n"
            "    with pytest.raises(sqlite3.IntegrityError):\n"
            "        store.insert(db, incident_key='inc-1', state='queued', job_ids=[], opened_at=AT)\n\n\n"
            "def test_a_value_outside_the_declared_ones_is_refused(db):\n"
            "    with pytest.raises(sqlite3.IntegrityError):\n"
            "        store.insert(db, incident_key='inc-2', state='frozzen', job_ids=[], opened_at=AT)\n"
        ),
        "objects/incident/operations/freeze.py": (
            "import sqlite3\n\nfrom ..generated import store\nfrom ..generated.model import Incident\n\n\n"
            "def freeze(db: sqlite3.Connection, id: int, job_ids: list[str]) -> Incident | None:\n"
            "    record = store.get(db, id)\n"
            "    return store.update_if(db, record, state='frozen', job_ids=job_ids, details={'jobs': len(job_ids)})\n"
        ),
        "objects/incident/tests/freeze_test.py": (
            "from datetime import datetime, timezone\n\n"
            "from objects import incident\nfrom objects.incident.generated import store\n\n"
            "AT = datetime(2026, 10, 2, 10, 0, tzinfo=timezone.utc)\n\n\n"
            "def test_lists_and_json_come_back_as_stored(db):\n"
            "    frozen = incident.freeze(db, incident.open(db, 'inc-1', AT).id, ['a', 'b'])\n"
            "    assert store.get(db, frozen.id) == frozen\n"
            "    assert (frozen.job_ids, frozen.details) == (['a', 'b'], {'jobs': 2})\n"
            "    assert store.find(db, job_ids=['a', 'b']) == [frozen]\n\n\n"
            "def test_update_if_writes_nothing_once_the_record_moved_on(db):\n"
            "    stale = incident.open(db, 'inc-1', AT)\n"
            "    store.update(db, stale, job_ids=['x'])\n"
            "    assert store.update_if(db, stale, state='frozen') is None\n"
            "    assert store.get(db, stale.id).state == 'queued'\n"
        ),
        "objects/breaker/operations/receive.py": (
            "import sqlite3\nfrom datetime import datetime\n\nfrom objects import incident, pool, telegram\n\n\n"
            "def receive(db: sqlite3.Connection, incident_key: str, at: datetime) -> int:\n"
            "    record = incident.open(db, incident_key, at)\n"
            "    return telegram.send(f'{record.incident_key} busy={pool.all_busy([4])}')\n"
        ),
        "objects/breaker/tests/receive_test.py": (
            "from datetime import datetime, timezone\n\nimport pytest\n\nfrom objects import breaker\n\n"
            "AT = datetime(2026, 10, 2, 10, 0, tzinfo=timezone.utc)\n\n\n"
            "def test_an_outside_call_without_an_answer_is_refused(db):\n"
            "    with pytest.raises(AssertionError, match='telegram.send talks to another system'):\n"
            "        breaker.receive(db, 'inc-1', AT)\n\n\n"
            "def test_a_fake_answers_and_records_the_call(db, outside):\n"
            "    outside.fake('telegram.send', lambda text: len(text))\n"
            "    assert breaker.receive(db, 'inc-1', AT) == len('inc-1 busy=True')\n"
            "    assert outside.calls == [('telegram.send', {'text': 'inc-1 busy=True'})]\n"
            "    with pytest.raises(KeyError):\n"
            "        outside.fake('pool.all_busy', True)\n"
        ),
    }
    written = {**stubs, **{path: _blob(text) for path, text in code.items()}}
    return base, draft, proposals.prepare(base, written, draft).tree


def test_new_types_parse_for_the_roles_they_fit():
    assert parse_type("list(string)", role="field").many
    assert parse_type("optional(list(int))", role="input").optional
    assert parse_type("one_of(open, closed)", role="field").choices == ("open", "closed")
    for text, role in (("list(json)", "field"), ("list(Board)", "input"), ("one_of(open)", "field"),
                       ("one_of(Open,closed)", "field"), ("optional(optional(int))", "field")):
        with pytest.raises(FactoryError):
            parse_type(text, role=role)


def test_roles_decide_what_is_generated():
    base, draft, candidate = _project()
    plan = proposals.validate(base, candidate, draft)
    tree = plan.tree
    generated = {path for path in tree if "/generated/" in path}
    assert generated == {
        "objects/incident/generated/__init__.py", "objects/incident/generated/model.py",
        "objects/incident/generated/store.py",
        "objects/pool/generated/__init__.py", "objects/pool/generated/settings.py",
    }
    migration = tree["migrations/start.sql"][1].decode()
    assert migration.count("CREATE TABLE") == 1
    assert "\"state\" TEXT NOT NULL CHECK (\"state\" IN ('queued', 'frozen'))" in migration
    assert 'CREATE UNIQUE INDEX "incident__incident_key__unique" ON "incident" ("incident_key");' in migration
    assert "role: outside" in tree["objects/telegram/object.yaml"][1].decode()
    assert "role:" not in tree["objects/incident/object.yaml"][1].decode()
    state = proposals.catalog(tree)["objects"]
    assert (state["Pool"]["role"], state["Breaker"]["role"]) == ("rules", "flow")
    assert "role" not in state["Incident"] and state["Incident"]["unique"] == [["incident_key"]]
    proposals.validate_snapshot(tree)


def test_the_generated_project_passes_its_own_tests(tmp_path):
    base, draft, candidate = _project()
    for path, (_, content) in proposals.validate(base, candidate, draft).tree.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "8 passed" in result.stdout


@pytest.mark.parametrize("path, content, message", [
    ("objects/incident/operations/open.py",
     "import urllib.request\n\n\ndef open(db, incident_key, at):\n    return None\n",
     "talks to another system; only an object with `role: outside`"),
    ("objects/breaker/operations/receive.py",
     "from objects.telegram import send\n\n\ndef receive(db, incident_key, at):\n    return send('x')\n",
     "so tests can replace it"),
    ("objects/pool/operations/all_busy.py",
     "def all_busy(db, running):\n    return True\n",
     r"must take exactly \(running\)"),
    ("objects/breaker/operations/receive.py",
     "def receive(incident_key, at):\n    return 1\n",
     r"must take exactly \(db, incident_key, at\)"),
])
def test_code_that_breaks_its_role_is_refused(path, content, message):
    base, draft, candidate = _project()
    with pytest.raises(FactoryError, match=message):
        proposals.validate(base, {**candidate, path: _blob(content)}, draft)


def test_roles_limit_what_an_object_may_use_and_hold():
    base, draft, candidate = _project()
    tree = proposals.validate(base, candidate, draft).tree
    current = proposals.catalog(tree)["objects"]

    reach = _draft("reach", Pool=(current["Pool"]["iteration"], [{"add_uses": "Incident"}]))
    _uses(reach, "Pool", "Incident")
    with pytest.raises(FactoryError, match="Pool is a rules object and may only use rules objects"):
        proposals.prepare(tree, tree, reach)

    hold = _draft("hold", Pool=(current["Pool"]["iteration"], [{"add_field": {"name": "size", "type": "int"}}]))
    with pytest.raises(FactoryError, match="a rules object stores nothing and cannot have fields"):
        proposals.prepare(tree, tree, hold)

    give = _draft("give", Breaker=(current["Breaker"]["iteration"], [_operation("pool", "Pool")]))
    with pytest.raises(FactoryError, match="Pool is a rules object and has no records"):
        proposals.prepare(tree, tree, give)

    with pytest.raises(FactoryError, match="role must be one of"):
        proposals.prepare(tree, tree, _draft("odd", Odd=(None, [{"add_object": {"role": "magic"}}])))


def test_unique_sets_and_settings_change_through_proposals():
    base, draft, candidate = _project()
    tree = proposals.validate(base, candidate, draft).tree
    iteration = proposals.catalog(tree)["objects"]["Incident"]["iteration"]

    more = _draft("more", Incident=(iteration, [
        {"add_field": {"name": "tags", "type": "list(string)", "default": ["new"]}},
        {"add_field": {"name": "source", "type": "optional(string)"}},
        {"add_unique": ["source", "state"]},
        {"add_setting": {"name": "recovery_after_seconds", "type": "int", "default": 120}},
    ]))
    plan = proposals.prepare(tree, tree, more)
    migration = plan.tree["migrations/more.sql"][1].decode()
    assert "ADD COLUMN \"tags\" TEXT NOT NULL DEFAULT '[\"new\"]';" in migration
    assert 'CREATE UNIQUE INDEX "incident__source__state__unique" ON "incident" ("source", "state");' in migration
    assert "recovery_after_seconds=_read('recovery_after_seconds', 'int', 120)" in (
        plan.tree["objects/incident/generated/settings.py"][1].decode()
    )
    after = proposals.catalog(plan.tree)["objects"]["Incident"]

    with pytest.raises(FactoryError, match="state is part of a unique set; remove_unique first"):
        proposals.prepare(plan.tree, plan.tree, _draft("drop", Incident=(after["iteration"], [
            {"remove_field": {"name": "state", "drops_data": True}},
        ])))
    undo = proposals.prepare(plan.tree, plan.tree, _draft("undo", Incident=(after["iteration"], [
        {"remove_unique": ["state", "source"]},
        {"change_setting": {"name": "recovery_after_seconds", "default": 60}},
    ])))
    assert 'DROP INDEX "incident__source__state__unique";' in undo.tree["migrations/undo.sql"][1].decode()
    assert proposals.catalog(undo.tree)["objects"]["Incident"]["unique"] == [["incident_key"]]

    for bad, message in (
        ({"add_field": {"name": "level", "type": "one_of(low,high)", "default": "medium"}}, "does not fit its type"),
        ({"add_unique": "tags"}, "there is no field 'tags'"),
        ({"add_unique": "job_ids"}, "list or json field"),
        ({"add_setting": {"name": "window", "type": "datetime"}}, "use string, int, float, bool"),
    ):
        with pytest.raises(FactoryError, match=message):
            proposals.prepare(tree, tree, _draft("bad", Incident=(iteration, [bad])))


def test_objects_without_the_new_features_keep_their_state():
    base = proposals.upgrade({})
    draft = _draft("plain", Widget=(None, [{"add_object": None}, {"add_field": {"name": "title", "type": "string"}}]))
    item = proposals.catalog(proposals.prepare(base, base, draft).tree)["objects"]["Widget"]
    assert set(item) == {"kind", "iteration", "fields", "operations", "internal", "key", "id"}


def test_refresh_rewrites_generated_files_and_keeps_every_iteration():
    base, draft, candidate = _project()
    tree = proposals.validate(base, candidate, draft).tree
    older = {
        **tree,
        "objects/incident/generated/store.py": _blob("# written by an earlier factory\n"),
        "objects/incident/generated/gone.py": _blob("# no longer produced\n"),
        "conftest.py": _blob("# written by an earlier factory\n"),
    }
    with pytest.raises(FactoryError, match="differs from the saved model projection|unexpected generated file"):
        proposals.validate_snapshot(older)
    assert proposals.refresh(older) == tree
    assert proposals.catalog(proposals.refresh(older)) == proposals.catalog(tree)


def test_a_note_with_quotes_still_gives_a_valid_stub():
    base = proposals.upgrade({})
    note = 'returns the ids under "jobs"'
    draft = _draft("quoted", Widget=(None, [
        {"add_object": {"role": "rules"}},
        {"add_operation": {"name": "pick", "output": "none", "note": note}},
        {"add_operation": {"name": "show", "output": "none", "note": 'says """ and a back\\slash'}},
    ]))
    tree = proposals.prepare(base, base, draft).tree
    for name in ("pick", "show"):
        compile(tree[f"objects/widget/operations/{name}.py"][1].decode(), name, "exec")
    assert note in tree["objects/widget/operations/pick.py"][1].decode()


def test_equivalence_files_ride_along_with_any_proposal_and_stay_out_of_the_tests():
    base, draft, candidate = _project()
    harness = {"equivalence/run.py": _blob("print('compare')\n"), "equivalence/test_scenarios.py": _blob("assert False\n")}
    plan = proposals.validate(base, proposals.prepare(base, {**candidate, **harness}, draft).tree, draft)
    assert plan.tree["equivalence/run.py"] == harness["equivalence/run.py"]
    assert "collect_ignore = ['equivalence']" in plan.tree["conftest.py"][1].decode()
    with pytest.raises(FactoryError, match="changed outside the declaration"):
        proposals.prepare(base, {**candidate, "tools/run.py": _blob("print('x')\n")}, draft)


def test_accepting_a_proposal_keeps_its_equivalence_files():
    base, draft, candidate = _project()
    harness = {"equivalence/run.py": _blob("print('compare')\n")}
    approved = proposals.validate(base, proposals.prepare(base, {**candidate, **harness}, draft).tree, draft)
    accepted = proposals.combine(base, approved)
    assert accepted.tree["equivalence/run.py"] == harness["equivalence/run.py"]
    assert accepted.tree == approved.tree


def test_apply_generates_files_while_the_code_is_unfinished_and_says_what_is_left():
    base, draft, candidate = _project()
    tree = proposals.validate(base, candidate, draft).tree
    iteration = proposals.catalog(tree)["objects"]["Pool"]["iteration"]
    change = _draft("more", Pool=(iteration, [
        {"change_operation": {"name": "all_busy", "note": "Also needs the limit.", "add_input": {"limit": "int"}}},
        _operation("idle", "bool", running="list(int)"),
    ]))
    with pytest.raises(FactoryError, match=r"must take exactly \(running, limit\)"):
        proposals.prepare(tree, tree, change)
    plan = proposals.prepare(tree, tree, change, strict=False)
    assert "objects/pool/operations/idle.py" in plan.tree
    assert "limit: int" in plan.tree["objects/pool/object.yaml"][1].decode()
    assert any("must take exactly (running, limit)" in message for message in plan.pending)
    untouched = _draft("later", Pool=(iteration, [{"change_operation": {"name": "all_busy", "note": "Clearer."}}]))
    assert proposals.prepare(tree, tree, untouched, strict=False).pending == (
        "object/Pool: the declared edit does not change item state yet",
    )
