import hashlib
import json
import pytest

from factory.model import FactoryError


def test_draft_round_trip_and_legacy_catalog():
    from factory.proposal_state import DRAFT, draft_bytes, make_draft, read_draft, upgrade, catalog

    tree = {
        "changes/0001-add-board.yaml": _blob(
            "name: add-board\nwhy: A board is needed.\nchange:\n  Board@0:\n    - add_object:\n"
        ),
        "changes/0002-add-sticker.yaml": _blob(
            "name: add-sticker\nwhy: A sticker is needed.\nchange:\n  Sticker@0:\n"
            "    - add_object:\n    - add_uses: Board\n"
        ),
        "changes/0003-sticker-label.yaml": _blob(
            "name: sticker-label\nwhy: Labels are needed.\nchange:\n  Sticker@1:\n"
            "    - add_field: {name: label, type: optional(string)}\n"
        ),
    }
    draft = make_draft("edit", "a" * 40, "b" * 40)
    assert read_draft({DRAFT: ("100644", draft_bytes(draft))}) == draft
    projection = catalog(tree)
    assert projection["objects"]["Sticker"]["iteration"].startswith("2-")
    assert any(link["target"] == "Board" for link in projection["relationships"].values())
    migrated = upgrade(tree)
    assert catalog(migrated) == projection
    assert {path for path in migrated if path.startswith("migrations/")} == {
        "migrations/0001_add_board.sql", "migrations/0002_add_sticker.sql", "migrations/0003_sticker_label.sql",
    }
    assert migrated["migrations/0003_sticker_label.sql"][1].endswith(b'ALTER TABLE "sticker" ADD COLUMN "label" TEXT;\n')


def _draft(proposal_state, id):
    draft = proposal_state.make_draft(id, "a" * 40)
    draft["purpose"] = "Change the model."
    return draft


def _app(*operations, iteration=None):
    return {"iteration": iteration, "intent": "Change the application.", "operations": list(operations)}


def _blob(content, mode="100644"):
    return mode, content.encode()


def _file(blob):
    return {"mode": blob[0], "sha256": hashlib.sha256(blob[1]).hexdigest()}


def test_application_authored_versions_and_candidate_validation():
    from factory import proposal_state as proposals

    base = proposals.upgrade({})
    make = _draft(proposals, "create")
    make["objects"]["Widget"] = _app(
        {"add_object": None}, {"add_operation": {"name": "show", "output": "none", "note": "Show it."}}
    )
    first = proposals.prepare(base, base, make)
    assert proposals.validate(base, first.tree, make) == first
    path = "objects/widget/operations/show.py"
    edit = _draft(proposals, "edit")
    edit["objects"]["Widget"] = _app(
        {"change_operation": {"name": "show", "note": "Show it differently."}}, iteration=first.changes[0]["after"]
    )
    variant = {**first.tree, path: _blob("def show(db):\n    return None\n")}
    second = proposals.prepare(first.tree, variant, edit)
    executable = proposals.prepare(first.tree, {**variant, path: ("100755", variant[path][1])}, edit)
    assert second.changes[0]["after"] != first.changes[0]["after"]
    assert second.changes[0]["after"] != executable.changes[0]["after"]
    with pytest.raises(FactoryError, match="parameters|exactly"):
        proposals.prepare(first.tree, {**variant, path: _blob("def show(db, extra):\n    pass\n")}, edit)
    with pytest.raises(FactoryError, match="object.yaml"):
        proposals.validate(first.tree, {**second.tree, "objects/widget/object.yaml": _blob("stale")}, edit)
    with pytest.raises(FactoryError, match="README.md"):
        proposals.prepare(first.tree, {**variant, "README.md": _blob("extra")}, edit)


def test_combine_selects_changes_and_retains_migration_order_and_pins():
    from factory import proposal_state as proposals

    base = proposals.upgrade({})
    draft = _draft(proposals, "z-create")
    draft["objects"] = {key: _app({"add_object": None}) for key in ("First", "Other")}
    approved = proposals.prepare(base, base, draft)
    picked = proposals.combine(base, approved, {"object/First"})
    assert set(proposals.catalog(picked.tree)["objects"]) == {"First"}
    assert picked.changes[0]["after"] == approved.changes[0]["after"]
    edit = _draft(proposals, "a-independent")
    edit["objects"]["Last"] = _app({"add_object": None})
    edit["requires"]["object/First"] = picked.changes[0]["after"]
    pending = proposals.prepare(picked.tree, picked.tree, edit)
    combined = proposals.combine(picked.tree, pending)
    order = json.loads(combined.tree[proposals.STATE][1])["migrations"]
    assert order == ["migrations/z-create.sql", "migrations/a-independent.sql"]
    with pytest.raises(FactoryError, match="object/First"):
        proposals.combine(base, pending)


def test_generic_fields_file_digests_and_link_cardinality():
    from factory import proposal_state as proposals

    rules = {
        "objects": {"script": {"fields": {"format": {"type": "string", "required": True, "values": ["csv"]}}, "files": ["*.sh"]}},
        "relationships": {"calls": {"source": ["script"], "target": ["script"], "max_per_source": 1}},
    }
    base = proposals.upgrade({proposals.RULES: _blob(json.dumps(rules))})
    draft = _draft(proposals, "scripts")
    candidate = dict(base)
    for name in ("Export", "Caller", "Other"):
        path = f"objects/{name.lower()}/run.sh"
        candidate[path] = _blob("echo hello\n", "100755")
        draft["objects"][name] = {"iteration": None, "intent": "Create a script.", "kind": "script", "fields": {"format": "csv"}, "files": {path: _file(candidate[path])}}
    link = {"iteration": None, "intent": "Call the export.", "value": {"kind": "calls", "source": "Caller", "target": "Export", "attributes": {}}}
    draft["relationships"]["call-export"] = link
    plan = proposals.prepare(base, candidate, draft)
    assert "objects/export/object.yaml" not in plan.tree
    assert proposals.catalog(plan.tree)["relationships"]["call-export"]["source"] == "Caller"
    with pytest.raises(FactoryError, match="object|Caller|Export"):
        proposals.combine(base, plan, {"relationship/call-export"})
    draft["relationships"]["call-other"] = {**link, "value": {**link["value"], "target": "Other"}}
    with pytest.raises(FactoryError, match="cardinality"):
        proposals.prepare(base, candidate, draft)
    with pytest.raises(FactoryError, match="digest|sha256|bytes"):
        proposals.prepare(base, {**candidate, "objects/export/run.sh": _blob("echo different\n", "100755")}, {**draft, "relationships": {}})


def test_snapshot_detects_migration_bytes_and_projects_uses_in_stable_order():
    from factory import proposal_state as proposals

    root = proposals.upgrade({})
    draft = _draft(proposals, "create")
    draft["objects"] = {name: _app({"add_object": None}) for name in ("Api", "Caller", "Tool")}
    draft["relationships"]["z-link"] = {
        "iteration": None, "intent": "Use Api.",
        "value": {"kind": "uses", "source": "Caller", "target": "Api", "attributes": {}},
    }
    base = proposals.prepare(root, root, draft).tree
    more = _draft(proposals, "add-link")
    more["relationships"]["a-link"] = {
        "iteration": None, "intent": "Use Tool.",
        "value": {"kind": "uses", "source": "Caller", "target": "Tool", "attributes": {}},
    }
    plan = proposals.prepare(base, base, more)
    proposals.validate_snapshot(plan.tree)
    assert proposals.catalog(plan.tree)["objects"]["Caller"] == proposals.catalog(base)["objects"]["Caller"]
    assert proposals.catalog(plan.tree)["relationships"]["a-link"]["target"] == "Tool"
    assert b"uses: [Tool, Api]" in plan.tree["objects/caller/object.yaml"][1]
    with pytest.raises(FactoryError, match="migrations/create.sql"):
        proposals.validate_snapshot({**plan.tree, "migrations/create.sql": _blob("SELECT 1;\n")})


def test_internal_tests_are_optional_authored_files_and_follow_object_removal():
    from factory import proposal_state as proposals

    base = proposals.upgrade({})
    draft = _draft(proposals, "create")
    draft["objects"]["Widget"] = _app({"add_object": None}, {"change_internal": {"note": "Create helpers."}})
    path = "objects/widget/tests/internal_test.py"
    empty = proposals.prepare(base, base, draft)
    assert path not in empty.tree
    written = _blob("def test_helper():\n    assert True\n")
    with_test = proposals.prepare(base, {**base, path: written}, draft)
    assert with_test.tree[path] == written
    assert with_test.changes[0]["after"] != empty.changes[0]["after"]
    proposals.validate_snapshot(with_test.tree)
    removal = _draft(proposals, "remove")
    removal["objects"]["Widget"] = _app({"remove_object": {"drops_data": True}}, iteration=with_test.changes[0]["after"])
    removed = proposals.prepare(with_test.tree, with_test.tree, removal)
    assert path not in removed.tree


def test_paths_match_recursively_only_beneath_the_declared_prefix():
    from factory import proposal_state as proposals

    rules = {"objects": {"script": {"files": ["src/**/tools/*.sh"]}}}
    base = proposals.upgrade({proposals.RULES: _blob(json.dumps(rules))})
    draft = _draft(proposals, "script")
    good = "objects/export/src/one/two/tools/run.sh"
    bad = "objects/export/unrelated/src/tools/run.sh"
    for path in (good, bad):
        script = _blob("echo hello\n", "100755")
        draft["objects"]["Export"] = {"iteration": None, "intent": "Create a script.", "kind": "script", "files": {path: _file(script)}}
        if path == good:
            assert proposals.prepare(base, {**base, path: script}, draft).tree[path] == script
        else:
            with pytest.raises(FactoryError, match="editable file patterns"):
                proposals.prepare(base, {**base, path: script}, draft)


def test_unrelated_preexisting_findings_do_not_block_but_affected_ones_do():
    from factory import proposal_state as proposals

    baseline = proposals.upgrade({})
    create = _draft(proposals, "create")
    create["objects"]["Old"] = _app({"add_object": None})
    base = proposals.prepare(baseline, baseline, create).tree
    extra = "objects/old/generated/stray.py"
    base[extra] = _blob("# old stray file\n")
    first = _draft(proposals, "first")
    first["objects"]["First"] = _app({"add_object": None})
    second = _draft(proposals, "second")
    second["objects"]["Second"] = _app({"add_object": None})
    one = proposals.prepare(base, base, first)
    two = proposals.prepare(base, base, second)
    accepted = proposals.combine(one.tree, two).tree
    assert extra in accepted
    assert set(proposals.catalog(accepted)["objects"]) == {"Old", "First", "Second"}
    edit = _draft(proposals, "touch-old")
    edit["objects"]["Old"] = _app(
        {"change_internal": {"note": "Create private helpers."}}, iteration=proposals.catalog(base)["objects"]["Old"]["iteration"]
    )
    with pytest.raises(FactoryError, match=extra):
        proposals.prepare(base, base, edit)


def test_invalid_relationship_kind_definition_reports_the_missing_rule():
    from factory import proposal_state as proposals

    rules = {"relationships": {"calls": {"attributes": {}}}}
    with pytest.raises(FactoryError, match=r"kinds\.json.*calls.*source.*target"):
        proposals.upgrade({proposals.RULES: _blob(json.dumps(rules))})


def test_iterations_read_as_a_count_and_a_digest():
    from factory import proposal_state as proposals

    base = proposals.upgrade({})
    make = _draft(proposals, "make")
    make["objects"]["Widget"] = _app(
        {"add_object": None}, {"add_operation": {"name": "show", "output": "none", "note": "Show it."}}
    )
    first = proposals.prepare(base, base, make)
    created = first.changes[0]["after"]
    assert created.startswith("1-") and proposals.ITERATION.fullmatch(created)
    assert f"version: {created}\n" in first.tree["objects/widget/object.yaml"][1].decode()

    edit = _draft(proposals, "edit")
    edit["objects"]["Widget"] = _app(
        {"change_operation": {"name": "show", "note": "Show it differently."}}, iteration=created
    )
    path = "objects/widget/operations/show.py"
    variant = {**first.tree, path: _blob("def show(db):\n    return None\n")}
    edited = proposals.prepare(first.tree, variant, edit).changes[0]["after"]
    assert edited.startswith("2-") and edited.split("-")[1] != created.split("-")[1]
    with pytest.raises(FactoryError, match="does not change"):
        proposals.prepare(first.tree, first.tree, edit)

    for stale in (1, "1", created.split("-")[1], "0-" + "a" * 16):
        edit["objects"]["Widget"]["iteration"] = stale
        with pytest.raises(FactoryError, match="iteration must look like"):
            proposals.prepare(first.tree, variant, edit)
    edit["objects"]["Widget"]["iteration"] = "1-" + "a" * 16
    with pytest.raises(FactoryError, match="expected iteration"):
        proposals.prepare(first.tree, variant, edit)
