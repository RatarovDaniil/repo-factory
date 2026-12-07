"""The `factory` command."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .model import FactoryError
from .project import apply, check_version, load_settings
from .scaffold import new_change, new_repo
from .validate import validate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory", description="Object-driven repositories.")
    parser.add_argument("--version", action="version", version=f"factory {__version__}")
    parser.add_argument("-C", dest="dir", default=".", help="project directory (default: current)")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("apply", help="write object.yaml, generated code, migrations and stubs from changes/")

    check = commands.add_parser("validate", help="run every check a pull request must pass")
    check.add_argument("--base", help="git ref this work started from (default: origin/main, then main)")
    check.add_argument("--no-confine", action="store_true", help="skip the check that the diff stays inside declared operations")
    check.add_argument("--no-tests", action="store_true", help="skip running the tests")

    change = commands.add_parser("new-change", help="start a change: a branch and a change file template")
    change.add_argument("name", help="short name, e.g. sticker-due-date")
    change.add_argument("--no-branch", action="store_true", help="do not create a git branch")

    repo = commands.add_parser("new-repo", help="create a new project")
    repo.add_argument("path")

    args = parser.parse_args(argv)
    root = Path(args.dir).resolve()
    try:
        if args.command == "new-repo":
            print("\n".join(new_repo(Path(args.path))))
            return 0
        check_version(load_settings(root))
        if args.command == "apply":
            done = apply(root)
            print("\n".join(done) if done else "nothing to do: everything is up to date")
            return 0
        if args.command == "new-change":
            print("\n".join(new_change(root, args.name, branch=not args.no_branch)))
            return 0
        checks = validate(root, base=args.base, confine=not args.no_confine, tests=not args.no_tests)
    except FactoryError as error:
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
