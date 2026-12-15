"""The `factory` command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .hosted import RELEASE
from .model import FactoryError
from .project import apply, check_version, load_settings
from .proposal_state import DRAFT, STATE
from .scaffold import new_change, new_repo, upgrade_project
from .validate import _check_tests, validate
from .workflow import DEFAULT_ACCEPTED, Workflow

REMOTE_READERS = {"new-change", "apply", "validate", "proposals", "catalog", "inspect", "checkout", "take"}


def _proposal_commands(commands):
    parser = commands.add_parser("upgrade", help="convert accepted history to the proposal workflow")
    parser.add_argument("--action-ref", default=RELEASE)

    parser = commands.add_parser("submit", help="validate and retain an exact committed proposal")
    parser.add_argument("revision", nargs="?", default="HEAD")
    parser.add_argument("--remote")

    parser = commands.add_parser("proposals", help="list pending proposals and their review decisions")
    parser.add_argument("--remote", help="read from the current state on this Git remote")

    parser = commands.add_parser("catalog", help="inspect the catalog of accepted or proposed source")
    parser.add_argument("revision", nargs="?")
    parser.add_argument("--kind")
    parser.add_argument("--id", dest="identity")
    parser.add_argument("--iteration")
    parser.add_argument("--connection")
    parser.add_argument("--remote", help="read from the current state on this Git remote")

    parser = commands.add_parser("inspect", help="show the exact proposal, item states and source diff")
    parser.add_argument("revision")
    parser.add_argument("--remote", help="read from the current state on this Git remote")

    parser = commands.add_parser("review", help="record an exact-revision review decision")
    parser.add_argument("revision")
    parser.add_argument("decision", choices=("approve", "deny"))
    parser.add_argument("--item")
    parser.add_argument("--actor", default="")
    parser.add_argument("--remote")

    parser = commands.add_parser("checkout", help="open an exact version in a separate working copy")
    parser.add_argument("revision")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--remote", help="read from the current state on this Git remote")

    parser = commands.add_parser("take", help="bring all or selected changes into a private worktree")
    parser.add_argument("revision")
    parser.add_argument("--item", action="append")
    parser.add_argument("--remote", help="read from the current state on this Git remote")

    parser = commands.add_parser("accept", help="apply the whole approved revision to accepted source")
    parser.add_argument("revision")
    parser.add_argument("--remote")


def _run_proposal(args, workflow):
    command = args.command
    if command == "new-change":
        if args.no_branch:
            raise FactoryError("the proposal workflow starts a separate branch")
        return workflow.start(args.name, args.base, args.replace)
    if command == "apply":
        changes, pending = workflow.prepare()
        return {"changes": changes, "still_to_do": pending} if pending else {"changes": changes}
    if command == "submit":
        return workflow.submit(args.revision, remote=args.remote)
    if command == "proposals":
        return workflow.proposals()
    if command == "catalog":
        return workflow.catalog(args.revision, kind=args.kind, identity=args.identity,
                                iteration=args.iteration, connection=args.connection)
    if command == "inspect":
        return workflow.inspect(args.revision)
    if command == "review":
        return workflow.review(args.revision, args.decision, item=args.item, actor=args.actor,
                               remote=args.remote)
    if command == "checkout":
        return {"revision": workflow.checkout(args.revision, args.destination.resolve())}
    if command == "take":
        return {"changes": workflow.take(args.revision, args.item)}
    if command == "accept":
        return workflow.accept(args.revision, remote=args.remote)
    raise FactoryError(f"unknown proposal command {command}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory", description="Object-driven repositories.")
    parser.add_argument("--version", action="version", version=f"factory {__version__}")
    parser.add_argument("-C", dest="dir", default=".", help="project directory (default: current)")
    parser.add_argument("--accepted", default=DEFAULT_ACCEPTED, help="authoritative accepted branch ref")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("apply", help="prepare the working copy from the change declaration")
    build.add_argument("--remote", help="get the starting revision from this Git remote")

    check = commands.add_parser("validate", help="run every check a pull request must pass")
    check.add_argument("--base", help="git ref this work started from (default: origin/main, then main)")
    check.add_argument("--no-confine", action="store_true", help="skip the check that the diff stays inside declared operations")
    check.add_argument("--no-tests", action="store_true", help="skip running the tests")
    check.add_argument("--remote", help="fetch accepted and proposal refs for read-only validation")
    check.add_argument("--proposal", action="store_true", help="check the current committed proposal")

    change = commands.add_parser("new-change", help="start a change: a branch and a change file template")
    change.add_argument("name", help="short name, e.g. sticker-due-date")
    change.add_argument("--no-branch", action="store_true", help="do not create a git branch")
    change.add_argument("--remote", help="start from the current state on this Git remote")
    change.add_argument("--base", help="accepted commit or exact submitted revision")
    change.add_argument("--replace", help="exact active revision to replace")

    repo = commands.add_parser("new-repo", help="create a new project")
    repo.add_argument("path")
    repo.add_argument("--legacy", action="store_true", help="create the previous numbered project format")
    repo.add_argument("--action-ref", default=RELEASE, help="trusted factory Action ref used by generated workflows")
    _proposal_commands(commands)

    args = parser.parse_args(argv)
    root = Path(args.dir).resolve()
    try:
        if args.command == "new-repo":
            destination = Path(args.path).resolve()
            result = new_repo(destination)
            if not args.legacy:
                upgrade_project(destination, initial=True, action_ref=args.action_ref)
            print("\n".join(result))
            return 0
        if args.command == "upgrade":
            load_settings(root)
            upgrade_project(root, action_ref=args.action_ref)
            print(f"Project uses item-versioned proposals and factory {__version__}")
            return 0
        check_version(load_settings(root))
        proposal = args.command == "validate" and args.proposal
        if (root / STATE).is_file() or (root / DRAFT).is_file() or proposal:
            workflow = Workflow(root, args.accepted)
            if args.command in REMOTE_READERS and args.remote:
                workflow.read_from(args.remote)
            if args.command == "validate":
                changes = workflow.validate(proposal=proposal)
                print(json.dumps({"changes": changes}, indent=2))
                if args.no_tests:
                    return 0
                result = _check_tests(root)
                print("\n".join(result.messages))
                return int(result.status == "FAIL")
            print(json.dumps(_run_proposal(args, workflow), indent=2, ensure_ascii=True))
            return 0
        if args.command == "apply":
            if args.remote:
                raise FactoryError("upgrade the project before preparing a versioned proposal")
            done = apply(root)
            print("\n".join(done) if done else "nothing to do: everything is up to date")
            return 0
        if args.command == "new-change":
            if args.base or args.replace or args.remote:
                raise FactoryError("upgrade the project before preparing a versioned proposal")
            print("\n".join(new_change(root, args.name, branch=not args.no_branch)))
            return 0
        if args.command != "validate":
            raise FactoryError("upgrade the project before using the proposal workflow")
        checks = validate(root, base=args.base, confine=not args.no_confine, tests=not args.no_tests)
    except (FactoryError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    for check in checks:
        print(f"{check.status:<5} {check.name}")
        for message in check.messages:
            print(f"      {message}")
    failed = [check.name for check in checks if check.status == "FAIL"]
    print()
    print(f"FAILED: {', '.join(failed)}" if failed else "all checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
