"""Round trips through the public proposal workflow and its Git publication boundary."""

import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from factory.workflow import Workflow

REPO = Path(__file__).resolve().parents[1]
DRAFT = ".factory/proposal.yaml"


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def cli(root, *args, succeeds=True):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "factory", "-C", str(root), *args],
        cwd=REPO, text=True, capture_output=True,
    )
    if succeeds:
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout
    assert result.returncode != 0, result.stdout
    return result.stdout + result.stderr


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "application"
    cli(tmp_path, "new-repo", str(root))
    git(root, "config", "user.name", "Factory Reviewer")
    git(root, "config", "user.email", "factory@example.test")
    git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A")
    git(root, "commit", "-m", "Initialize")
    return root


def propose(root, name, objects, *, requires=None, base=None, replaces=None):
    start = ["--base", base] if base else ["--replace", replaces] if replaces else []
    cli(root, "new-change", name, *start)
    path = root / DRAFT
    assert path.is_file(), "new-change must put a declaration independent of a global sequence in the draft"
    draft = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert draft["requires"] == {}
    draft["purpose"] = name
    draft["objects"] = objects
    draft["requires"] = requires or {}
    path.write_text(yaml.safe_dump(draft), encoding="utf-8")
    cli(root, "apply")
    git(root, "add", "-A")
    git(root, "commit", "-m", name)
    revision = git(root, "rev-parse", "HEAD")
    cli(root, "submit", revision)
    return revision


def create(name):
    return {name: {"iteration": None, "intent": f"Create {name}", "operations": [{"add_object": {}}]}}


def object_iteration(root, name):
    return json.loads(cli(root, "catalog"))["objects"][name]["iteration"]


def test_independent_proposals_apply_and_keep_exact_review(project):
    sticker = propose(project, "add-sticker", create("Sticker"))
    label = propose(project, "add-label", create("Label"))
    pending = json.loads(cli(project, "proposals"))
    assert {row["revision"] for row in pending} == {sticker, label}
    inspected = json.loads(cli(project, "inspect", sticker))
    assert inspected["purpose"] == "add-sticker"
    assert inspected["changes"][0]["key"] == "object/Sticker"
    expected = inspected["changes"][0]["after"]
    cli(project, "review", sticker, "approve", "--item", "object/Sticker")
    assert "approval" in cli(project, "accept", sticker, succeeds=False).lower()
    cli(project, "review", sticker, "approve")
    cli(project, "review", label, "approve")
    cli(project, "accept", label)
    cli(project, "accept", sticker)
    assert object_iteration(project, "Sticker") == expected
    assert object_iteration(project, "Label")
    assert json.loads(cli(project, "proposals")) == []


def test_follow_on_with_no_item_dependency_can_apply_first(project):
    earlier = propose(project, "add-board", create("Board"))
    later = propose(project, "add-label", create("Label"), base=earlier)
    cli(project, "review", later, "approve")
    cli(project, "accept", later)
    accepted = json.loads(cli(project, "catalog"))
    assert set(accepted["objects"]) == {"Label"}
    assert json.loads(cli(project, "proposals"))[0]["revision"] == earlier


def test_changed_explicit_pin_blocks_shared_write(project):
    board = propose(project, "add-board", create("Board"))
    cli(project, "review", board, "approve")
    cli(project, "accept", board)
    v1 = object_iteration(project, "Board")
    label = propose(project, "add-label", create("Label"), requires={"object/Board": v1})
    board_update = propose(
        project, "edit-board",
        {"Board": {"iteration": v1, "intent": "Add colour", "operations": [
            {"add_field": {"name": "colour", "type": "optional(string)"}}],
        }},
    )
    cli(project, "review", label, "approve")
    cli(project, "review", board_update, "approve")
    cli(project, "accept", board_update)
    accepted = git(project, "rev-parse", "main")
    assert "board" in cli(project, "accept", label, succeeds=False).lower()
    assert git(project, "rev-parse", "main") == accepted


def test_selective_reuse_only_changes_working_copy(project, tmp_path):
    revision = propose(project, "two-objects", create("Board") | create("Label"))
    accepted_before = git(project, "rev-parse", "main")
    private = tmp_path / "private"
    cli(project, "checkout", "main", str(private))
    cli(private, "take", revision, "--item", "object/Board")
    assert (private / "objects" / "board" / "object.yaml").exists()
    assert not (private / "objects" / "label").exists()
    assert git(project, "rev-parse", "main") == accepted_before


def test_replacement_retains_original_but_needs_its_own_review(project):
    first = propose(project, "first", create("Board"))
    cli(project, "review", first, "approve")
    second = propose(project, "second", create("Board") | create("Label"), replaces=first)
    assert json.loads(cli(project, "inspect", first))["review"]["whole"] == "approve"
    assert json.loads(cli(project, "inspect", second))["review"]["whole"] is None
    assert "active" in cli(project, "accept", first, succeeds=False)
    assert "approval" in cli(project, "accept", second, succeeds=False)


def test_remote_submit_review_read_and_accept(project, tmp_path, monkeypatch):
    remote = tmp_path / "host.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    git(project, "remote", "add", "origin", str(remote))
    git(project, "push", "origin", "main")
    viewer = tmp_path / "viewer"
    git(tmp_path, "clone", str(remote), str(viewer))
    main_before = git(viewer, "rev-parse", "HEAD")

    left = propose(project, "add-board", create("Board"))
    right = propose(project, "add-label", create("Label"))
    propose(project, "private", create("Private"))
    local_refs = git(project, "for-each-ref", "refs/heads/factory")
    for revision in (left, right):
        id = json.loads(cli(project, "inspect", revision))["purpose"]
        git(project, "push", "origin", f"{revision}:refs/heads/{id}")
    git(project, "switch", "--detach", "main")
    for branch in ("add-board", "add-label"):
        git(project, "fetch", "origin", f"refs/heads/{branch}")
        cli(project, "submit", git(project, "rev-parse", "FETCH_HEAD"), "--remote", "origin")
    assert "declaration" in cli(viewer, "validate", "--proposal", "--remote", "origin",
                                "--no-tests", succeeds=False)
    pending = json.loads(cli(viewer, "proposals", "--remote", "origin"))
    assert {row["revision"] for row in pending} == {left, right}
    assert all(row["whole"] is None for row in pending)
    cli(viewer, "checkout", left, str(tmp_path / "opened"), "--remote", "origin")
    assert (tmp_path / "opened" / "objects" / "board" / "object.yaml").is_file()
    assert git(viewer, "rev-parse", "HEAD") == main_before

    for revision in (left, right):
        cli(project, "review", revision, "approve", "--remote", "origin")
        reviewed = json.loads(cli(viewer, "inspect", revision, "--remote", "origin"))
        assert reviewed["review"]["whole"] == "approve"

    git(viewer, "config", "user.name", "Factory Publisher")
    git(viewer, "config", "user.email", "factory@example.test")
    publishing = Workflow(project)
    original_run = publishing.repo.run
    won_first = None

    def run_after_other_apply(*args, **kwargs):
        nonlocal won_first
        if args[0] == "push" and won_first is None:
            won_first = Workflow(viewer).accept(left, remote="origin")["accepted"]
        return original_run(*args, **kwargs)

    monkeypatch.setattr(publishing.repo, "run", run_after_other_apply)
    applied = publishing.accept(right, remote="origin")["accepted"]
    assert git(project, "rev-parse", f"{applied}^") == won_first
    shared = json.loads(cli(viewer, "catalog", "--remote", "origin"))
    assert set(shared["objects"]) == {"Board", "Label"}
    ids = {row["revision"]: row["id"] for row in pending}
    state = json.loads(git(viewer, "show", "origin/main:.factory/state.json"))
    assert state["migrations"] == [f"migrations/{ids[revision]}.sql" for revision in (left, right)]
    assert json.loads(cli(viewer, "proposals", "--remote", "origin")) == []
    assert git(viewer, "rev-parse", "HEAD") == main_before
    assert git(project, "rev-parse", "main") == main_before
    assert git(project, "for-each-ref", "refs/heads/factory") == local_refs
    assert git(project, "for-each-ref", "refs/factory/transaction") == ""


def test_fresh_clone_with_line_ending_conversion(project, tmp_path):
    viewer = tmp_path / "crlf"
    git(tmp_path, "clone", "-c", "core.autocrlf=true", str(project), str(viewer))
    git(viewer, "config", "user.name", "Factory Author")
    git(viewer, "config", "user.email", "factory@example.test")
    readme = (viewer / "README.md").read_bytes()
    assert b"\r\n" in readme
    revision = propose(viewer, "add-board", create("Board"))
    assert (viewer / "README.md").read_bytes() == readme
    assert json.loads(cli(viewer, "catalog", revision))["objects"]["Board"]["iteration"]


def test_accepted_proposal_is_kept_readable_on_the_accepted_branch(project):
    board = propose(project, "add-board", create("Board"))
    cli(project, "review", board, "approve")
    cli(project, "accept", board)
    kept = [path for path in git(project, "ls-tree", "-r", "--name-only", "main", "changes/").splitlines()
            if path.endswith(".yaml")]
    assert len(kept) == 1 and kept[0].startswith("changes/add-board-")
    record = yaml.safe_load(git(project, "show", f"main:{kept[0]}"))
    assert record["purpose"] == "add-board" and record["objects"]["Board"]["intent"] == "Create Board"
    assert Path(kept[0]).stem == record["id"]

    version = object_iteration(project, "Board")
    assert version.startswith("1-")
    follow_on = propose(project, "edit-board", {"Board": {"iteration": version, "intent": "Add colour", "operations": [
        {"add_field": {"name": "colour", "type": "optional(string)"}}]}})
    cli(project, "review", follow_on, "approve")
    cli(project, "accept", follow_on)
    assert object_iteration(project, "Board").startswith("2-")
    assert len(git(project, "ls-tree", "-r", "--name-only", "main", "changes/").splitlines()) >= 2
    git(project, "switch", "--detach", "main")
    cli(project, "validate", "--no-tests")


def test_new_projects_pin_the_released_action(project):
    from factory import __version__

    for name in ("validate.yml", "proposals.yml"):
        text = (project / ".github/workflows" / name).read_text(encoding="utf-8")
        assert f"repo-factory@v{__version__}" in text and "repo-factory@main" not in text
    assert (project / "README.md").read_text(encoding="utf-8").startswith("# ")
