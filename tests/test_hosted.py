import os
import shutil
import subprocess
from importlib.util import find_spec
from pathlib import Path

import pytest
import yaml


def load_workflows(action_ref="main"):
    assert find_spec("factory.hosted") is not None, "Missing hosted workflow generator"
    from factory.hosted import workflows

    # GitHub interprets `on` as a key rather than a YAML 1.1 boolean.
    return {
        path: yaml.load(source, Loader=yaml.BaseLoader)
        for path, source in workflows(action_ref).items()
    }


def git(root, *args):
    return subprocess.check_output(("git", *args), cwd=root, text=True).strip()


def run_step(root, step, **env):
    bash = shutil.which("bash")
    if os.name == "nt":
        bash = str(Path(git(root, "--exec-path")).parents[2] / "bin" / "bash.exe")
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-euo", "pipefail", "-c", step["run"]],
        cwd=root,
        env=dict(os.environ, **env),
        capture_output=True,
        text=True,
    )


def commit(root, message):
    git(root, "-c", "user.name=Tester", "-c", "user.email=test@example.com", "commit",
        "--quiet", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


def test_pull_request_validation_checks_exact_head_with_read_access():
    workflow = load_workflows("release/v2")[".github/workflows/validate.yml"]
    assert list(workflow["on"]) == ["pull_request"]
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["validate"]
    assert "environment" not in job
    steps = job["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.event.pull_request.head.sha }}"
    assert steps[1]["uses"] == "RatarovDaniil/repo-factory@release/v2"
    assert steps[1]["with"] == {
        "operation": "validate",
        "revision": "${{ github.event.pull_request.head.sha }}",
    }


def test_manual_operations_have_distinct_approval_environments():
    workflow = load_workflows()[".github/workflows/proposals.yml"]
    assert list(workflow["on"]) == ["workflow_dispatch"]
    assert workflow["on"]["workflow_dispatch"]["inputs"]["operation"]["options"] == ["submit", "review", "apply"]
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] == "false"
    jobs = workflow["jobs"]
    assert {name: job["environment"] for name, job in jobs.items() if "environment" in job} == {
        "review": "factory-review",
        "apply": "factory-apply",
    }
    for name in ("review", "apply"):
        job = jobs[name]
        assert f"inputs.operation == '{name}'" in job["if"]
        assert "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)" in job["if"]
        assert "github.ref_protected" in job["if"]
        checkout, factory = job["steps"][0], job["steps"][-1]
        assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
        assert checkout["with"]["token"] == "${{ secrets.FACTORY_WRITE_TOKEN || github.token }}"
        assert job["permissions"] == {"contents": "write"}
        assert factory["with"]["operation"] == {"review": "${{ inputs.operation }}", "apply": "accept"}[name]
        assert factory["with"]["revision"] == "${{ inputs.revision }}"
    assert "inputs.operation == 'submit'" in jobs["review"]["if"]


def test_apply_requires_read_only_validation_of_the_stored_revision():
    workflow = load_workflows()[".github/workflows/proposals.yml"]
    jobs = workflow["jobs"]
    check = jobs["validate"]
    assert jobs["apply"]["needs"] == "validate"
    assert check["if"] == jobs["apply"]["if"]
    assert workflow["permissions"] == {"contents": "read"}
    assert "environment" not in check
    assert check["steps"][0]["with"] == {"ref": "${{ github.sha }}", "fetch-depth": "0"}
    assert check["steps"][-1]["with"] == {
        "operation": "validate", "revision": "${{ inputs.revision }}",
    }


@pytest.mark.parametrize("same_revision", [True, False])
def test_validate_before_apply_uses_the_exact_stored_revision(tmp_path, same_revision):
    verification = load_workflows()[".github/workflows/proposals.yml"]["jobs"]["validate"]["steps"][1]
    git(tmp_path, "init", "--quiet", "-b", "main")
    accepted = commit(tmp_path, "Accepted")
    proposal = commit(tmp_path, "Proposal")
    git(tmp_path, "reset", "--hard", accepted)
    git(tmp_path, "update-ref", f"refs/heads/factory/submissions/{proposal}",
        proposal if same_revision else accepted)
    git(tmp_path, "remote", "add", "origin", ".")

    result = run_step(tmp_path, verification, REVISION=proposal)
    assert (result.returncode == 0) == same_revision, result.stderr
    assert git(tmp_path, "rev-parse", "HEAD") == (proposal if same_revision else accepted)


@pytest.mark.parametrize("case", ["current", "submit", "changed", "invalid PR", "invalid revision", "invalid decision"])
def test_review_checks_pull_request_revision_without_checking_it_out(tmp_path, case):
    workflow = load_workflows()[".github/workflows/proposals.yml"]
    verification = workflow["jobs"]["review"]["steps"][1]

    git(tmp_path, "init", "--quiet", "-b", "main")
    proposal = commit(tmp_path, "Proposal")
    git(tmp_path, "update-ref", "refs/pull/42/head", proposal)
    accepted = commit(tmp_path, "Accepted")
    git(tmp_path, "remote", "add", "origin", ".")

    result = run_step(
        tmp_path, verification,
        PR_NUMBER="invalid number" if case == "invalid PR" else "42",
        REVISION={"changed": accepted, "invalid revision": "HEAD"}.get(case, proposal),
        OPERATION="submit" if case == "submit" else "review",
        DECISION="none" if case in {"submit", "invalid decision"} else "approve",
    )
    successful = case in {"current", "submit"}
    assert (result.returncode == 0) == successful, result.stderr
    assert git(tmp_path, "rev-parse", "HEAD") == accepted
    assert git(tmp_path, "rev-parse", "--abbrev-ref", "HEAD") == ("HEAD" if successful else "main")
    if case.startswith("invalid"):
        assert not (tmp_path / ".git" / "FETCH_HEAD").exists()


@pytest.mark.parametrize("valid_revision", [True, False])
def test_apply_requires_exact_revision_and_detaches_trusted_checkout(tmp_path, valid_revision):
    workflow = load_workflows()[".github/workflows/proposals.yml"]
    verification = workflow["jobs"]["apply"]["steps"][1]
    git(tmp_path, "init", "--quiet", "-b", "main")
    accepted = commit(tmp_path, "Accepted")
    result = run_step(tmp_path, verification, REVISION="1" * 40 if valid_revision else "main")
    assert (result.returncode == 0) == valid_revision, result.stderr
    assert git(tmp_path, "rev-parse", "HEAD") == accepted
    assert git(tmp_path, "rev-parse", "--abbrev-ref", "HEAD") == ("HEAD" if valid_revision else "main")
