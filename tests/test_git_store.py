"""Git storage tests using disposable real repositories."""

import os
import subprocess

import pytest

from factory.git_store import GitError, RefConflict, Repository


def git(root, *args, data=None):
    return subprocess.run(
        ["git", "-C", str(root), *args], input=data, capture_output=True, check=True
    ).stdout


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "Factory tests")
    git(tmp_path, "config", "user.email", "factory@example.test")
    git(tmp_path, "config", "core.autocrlf", "false")
    return Repository(tmp_path)


def test_commit_preserves_exact_bytes_modes_and_tree_identity(repo):
    special = "nested/filename with spaces.bin"
    if os.name != "nt":
        special = "nested/tab\tand newline\n.bin"
    original = {special: ("100755", b"\x00\xff\r\n"), "notes": ("100644", b"one\n")}
    first = repo.commit(original, None, "Original")
    repo.update({"refs/heads/main": (first, None)})
    second = repo.commit({**original, "notes": ("100644", b"two\n")}, first, "Replacement")
    repo.update({"refs/heads/main": (second, first)})

    assert repo.current_branch() == "refs/heads/main"
    assert repo.resolve("HEAD") == second
    assert repo.tree(first) == original
    assert repo.tree(second)["notes"] == ("100644", b"two\n")
    assert repo.ancestor(first, second)
    assert not repo.ancestor(second, first)
    assert git(repo.root, "ls-files", "-z") == b""


def test_ref_transaction_rejects_bad_expected_ref_without_partial_updates(repo):
    first = repo.commit({}, None, "Base")
    next_commit = repo.commit({}, first, "Next")
    main = "refs/heads/main"
    proposal = "refs/factory/proposals/one"
    review = "refs/factory/reviews/one"
    repo.update({main: (first, None), proposal: (next_commit, None)})
    assert repo.ref(review) is None
    with pytest.raises(RefConflict):
        repo.update({main: (next_commit, first), review: (next_commit, None)},
                    verifies={proposal: first})
    assert repo.ref(main) == first
    assert repo.ref(review) is None

    repo.update({main: (next_commit, first), review: (next_commit, None)},
                verifies={proposal: next_commit})
    assert repo.refs("refs/factory/") == {proposal: next_commit, review: next_commit}


def test_materialize_is_exact_and_isolated(repo, tmp_path):
    content = {"code": ("100755", b"script\n"), "payload": ("100644", b"\x00\xff")}
    commit = repo.commit(content, None, "Base")
    destination = tmp_path / "checkout"
    repo.materialize(commit, destination)
    checkout = Repository(destination)
    assert checkout.resolve("HEAD") == commit
    assert checkout.current_branch() is None
    assert checkout.worktree() == content
    (destination / "payload").write_bytes(b"edited")
    assert checkout.worktree()["payload"] == ("100644", b"edited")
    assert repo.tree(commit) == content
    with pytest.raises(GitError, match="empty"):
        repo.materialize(commit, destination)


def test_nested_project_reads_scoped_files_but_cannot_commit_partial_tree(repo):
    original = {
        "other.txt": ("100644", b"other"),
        "example/.gitignore": ("100644", b"ignored\n"),
        "example/tracked": ("100644", b"committed"),
    }
    commit = repo.commit(original, None, "Base")
    target = repo.root / "isolated"
    repo.materialize(commit, target)
    nested = Repository(target / "example")
    (nested.root / "tracked").write_bytes(b"working")
    (nested.root / "new").write_bytes(b"untracked")
    (nested.root / "ignored").write_bytes(b"ignored")

    assert nested.tree(commit) == {
        ".gitignore": original["example/.gitignore"],
        "tracked": original["example/tracked"],
    }
    assert nested.worktree() == {
        ".gitignore": original["example/.gitignore"],
        "tracked": ("100644", b"working"),
        "new": ("100644", b"untracked"),
    }
    with pytest.raises(GitError, match="root"):
        nested.commit(nested.worktree(), commit, "Partial")


def test_write_preserves_edits_and_rejects_unsafe_paths(repo):
    previous = {"a": ("100644", b"old"), "b": ("100644", b"old")}
    repo.write(previous, {})
    (repo.root / "b").write_bytes(b"user edit")

    with pytest.raises(GitError, match="b"):
        repo.write({"a": ("100644", b"new"), "b": ("100644", b"new")}, previous)
    assert (repo.root / "a").read_bytes() == b"old"
    assert (repo.root / "b").read_bytes() == b"user edit"
    with pytest.raises(GitError, match="path"):
        repo.write({"../escaped": ("100644", b"wrong")}, {})
    with pytest.raises(GitError, match="path"):
        repo.commit({".git/config": ("100644", b"wrong")}, None, "Unsafe")
    with pytest.raises(GitError, match="regular"):
        repo.commit({"link": ("120000", b"a")}, None, "Symlink")
    repo.write({"nested/c": ("100644", b"new")}, previous | {"b": ("100644", b"user edit")})
    assert repo.worktree() == {"nested/c": ("100644", b"new")}


def test_snapshot_rejects_nonregular_git_tree(repo):
    blob = git(repo.root, "hash-object", "-w", "--stdin", data=b"target").strip()
    tree = git(repo.root, "mktree", data=b"120000 blob " + blob + b"\tlink\n").strip()
    commit = git(repo.root, "commit-tree", tree.decode(), "-m", "Untrusted tree").decode().strip()
    with pytest.raises(GitError, match="regular"):
        repo.tree(commit)


def test_worktree_writes_file_directory_replacements_without_losing_untracked_files(repo):
    original = {"node": ("100644", b"parent")}
    replacement = {"node/child": ("100644", b"child")}
    repo.write(original, {})
    repo.write(replacement, original)
    (repo.root / "node" / "untracked").write_bytes(b"keep")

    with pytest.raises(GitError, match="untracked"):
        repo.write(original, replacement)
    assert repo.worktree() == replacement | {"node/untracked": ("100644", b"keep")}

    (repo.root / "node" / "untracked").unlink()
    repo.write(original, replacement)
    assert repo.worktree() == original


def test_materialize_does_not_run_checkout_hooks_or_transform_bytes(repo, tmp_path):
    git(repo.root, "config", "core.autocrlf", "true")
    git(repo.root, "config", "filter.untrusted.smudge", "exit 1")
    git(repo.root, "config", "filter.untrusted.required", "true")
    hooks = repo.root / ".git" / "hooks"
    hook = hooks / "post-checkout"
    hook.write_bytes(b"#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    content = {
        ".gitattributes": ("100644", b"*.txt text filter=untrusted\n"),
        "sensitive.txt": ("100644", b"exact\n"),
    }

    commit = repo.commit(content, None, "Base")
    destination = tmp_path / "exact"
    repo.materialize(commit, destination)
    assert Repository(destination).worktree() == content


def test_ref_transaction_leaves_symbolic_alias_unchanged(repo):
    first = repo.commit({}, None, "Base")
    changed = repo.commit({}, first, "Changed")
    branch = "refs/heads/main"
    alias = "refs/factory/alias"
    repo.update({branch: (first, None)})
    git(repo.root, "symbolic-ref", alias, branch)

    with pytest.raises(GitError, match="direct ref"):
        repo.update({alias: (changed, first)})

    assert repo.ref(branch) == first
    assert git(repo.root, "symbolic-ref", alias).strip().decode() == branch


def test_snapshot_ignores_local_replace_refs(repo):
    original = {"file": ("100644", b"reviewed")}
    first = repo.commit(original, None, "Original")
    changed = repo.commit({"file": ("100644", b"unreviewed")}, None, "Other")
    git(repo.root, "replace", first, changed)

    assert repo.resolve(first) == first
    assert repo.tree(first) == original


def test_write_rolls_back_after_later_failure_without_overwriting_edit(repo, monkeypatch):
    previous = {path: ("100644", b"before") for path in ("a", "b", "z")}
    after = {path: ("100644", b"after") for path in previous}
    repo.write(previous, {})
    replace = type(repo.root).replace

    def fail_last(source, target):
        if target.name == "z":
            (repo.root / "b").write_bytes(b"intervening edit")
            raise OSError("write failed")
        return replace(source, target)

    monkeypatch.setattr(type(repo.root), "replace", fail_last)
    with pytest.raises(GitError, match="b"):
        repo.write(after, previous)
    assert repo.worktree() == previous | {"b": ("100644", b"intervening edit")}


def test_write_preserves_new_and_changed_executable_modes(repo):
    original = {"existing": ("100644", b"original"), "unrelated": ("100644", b"unrelated")}
    revision = repo.commit(original, None, "Base")
    target = repo.root / "isolated"
    repo.materialize(revision, target)
    checkout = Repository(target)
    (target / "unrelated").write_bytes(b"user edit")
    (target / "existing").write_bytes(b"unstaged edit")
    previous = checkout.worktree()
    desired = previous | {
        "existing": ("100755", b"unstaged edit"),
        "new-script": ("100755", b"new executable"),
    }

    checkout.write(desired, previous)

    assert checkout.worktree() == desired
    assert git(target, "show", ":existing") == b"original"
    assert git(target, "show", ":unrelated") == b"unrelated"


@pytest.mark.parametrize("mode", ["100644", "100755"])
def test_write_preserves_mode_in_tracked_file_to_folder_edit(repo, mode):
    original = {"node": ("100644", b"parent")}
    revision = repo.commit(original, None, "Base")
    target = repo.root / "isolated"
    repo.materialize(revision, target)
    checkout = Repository(target)
    replacement = {"node/run.exe": (mode, b"child")}

    checkout.write(replacement, original)

    assert checkout.worktree() == replacement
