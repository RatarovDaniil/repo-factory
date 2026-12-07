"""A project on disk: its settings, `factory apply`, and git helpers."""

from __future__ import annotations

import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .changes import State, load_changes, replay
from .generate import derived_files, stub_files
from .model import FactoryError, snake


@dataclass
class Settings:
    factory_version: str
    allowed_imports: list[str] = field(default_factory=list)


def load_settings(root: Path) -> Settings:
    path = root / "factory.toml"
    if not path.is_file():
        raise FactoryError(f"{root} is not a factory project: factory.toml is missing")
    data = tomllib.loads(path.read_text())
    return Settings(str(data.get("factory_version", "")), list(data.get("allowed_imports", [])))


def check_version(settings: Settings) -> None:
    if settings.factory_version != __version__:
        raise FactoryError(
            f"factory.toml asks for factory {settings.factory_version}, "
            f"but this is factory {__version__}; install the matching version"
        )


def build(root: Path) -> tuple[State, dict[str, str]]:
    """Replay changes/ and return the object model with every derived file."""
    state = replay(load_changes(root))
    return state, derived_files(state)


def stray_files(root: Path, state: State, derived: dict[str, str]) -> list[str]:
    """Files in factory-owned folders that the factory would not write."""
    owned = [root / "migrations", *(root / obj.folder / "generated" for obj in state.objects.values())]
    stray = []
    for folder in owned:
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            rel = path.relative_to(root).as_posix()
            if path.is_file() and "__pycache__" not in path.parts and rel not in derived:
                stray.append(rel)
    return sorted(stray)


def apply(root: Path) -> list[str]:
    """Bring every derived file in line with changes/. Returns what was done."""
    state, derived = build(root)
    done = []
    for rel, content in derived.items():
        path = root / rel
        if not path.is_file() or path.read_text() != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            done.append(f"wrote    {rel}")
    for rel, content in stub_files(state).items():
        path = root / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            done.append(f"stub     {rel}   <- fill this in")
    for rel in stray_files(root, state, derived):
        (root / rel).unlink()
        done.append(f"deleted  {rel}")
    for name in state.removed_objects - set(state.objects):
        folder = root / "objects" / snake(name)
        if folder.is_dir():
            shutil.rmtree(folder)
            done.append(f"deleted  objects/{snake(name)}/")
    for name, operation in state.removed_operations:
        obj = state.objects.get(name)
        if obj is None or obj.operation(operation):
            continue
        for rel in (f"{obj.folder}/operations/{operation}.py", f"{obj.folder}/tests/{operation}_test.py"):
            if (root / rel).is_file():
                (root / rel).unlink()
                done.append(f"deleted  {rel}")
    return done


# ---------------------------------------------------------------- git


def git(root: Path, *args: str) -> str | None:
    """Run git in the project. Returns stdout, or None when the command fails."""
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return result.stdout if result.returncode == 0 else None


def find_base(root: Path, requested: str | None) -> str | None:
    """The commit this work started from, or None when there is nothing to compare with."""
    if git(root, "rev-parse", "--git-dir") is None or git(root, "rev-parse", "HEAD") is None:
        if requested:
            raise FactoryError("--base was given, but this is not a git repository with commits")
        return None
    candidates = [requested] if requested else ["origin/main", "main"]
    for candidate in candidates:
        merge_base = git(root, "merge-base", candidate, "HEAD")
        if merge_base:
            return merge_base.strip()
    if requested:
        raise FactoryError(f"base {requested!r} was not found; fetch it first")
    return None


def changed_paths(root: Path, base: str) -> dict[str, str]:
    """Paths (relative to the project) that differ from base, with status A, M or D."""
    changed = {}
    diff = git(root, "diff", "--name-status", "--no-renames", "--relative", base, "--", ".") or ""
    for line in diff.splitlines():
        status, _, path = line.partition("\t")
        changed[path] = status[:1]
    untracked = git(root, "ls-files", "--others", "--exclude-standard", "--", ".") or ""
    for path in untracked.splitlines():
        changed[path] = "A"
    return changed
