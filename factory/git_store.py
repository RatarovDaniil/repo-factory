"""Exact Git snapshots, conditional ref updates and safe working-tree writes."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Mapping

Tree = dict[str, tuple[str, bytes]]
_MODES = {"100644", "100755"}
_OBJECT_ID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")
_WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])\Z", re.I)


class GitError(ValueError):
    """The repository operation could not be completed."""


class RefConflict(GitError):
    """A ref transaction could not acquire all expected versions."""


def _path_parts(path: str) -> list[str]:
    parts = path.split("/")
    if "\\" in path or "\0" in path or any(
        part.casefold() in {"", ".", "..", ".git"} for part in parts
    ):
        raise GitError(f"unsafe repository path {path!r}")
    if os.name == "nt" and any(
        part.endswith((" ", "."))
        or re.fullmatch(r"git~[0-9]+", part, re.I)
        or _WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0].rstrip())
        or any(ord(char) < 32 or char in '<>:"|?*' for char in part)
        for part in parts
    ):
        raise GitError(f"unsafe repository path {path!r}")
    return parts


def _regular(mode: str, path: str) -> None:
    if mode not in _MODES:
        raise GitError(f"{path!r} must be a regular file, got Git mode {mode}")


def _validate_tree(tree: Tree) -> None:
    files: set[str] = set()
    directories: dict[str, str] = {}
    for path, (mode, content) in tree.items():
        parts = _path_parts(path)
        key = path.casefold()
        if key in files:
            raise GitError(f"colliding repository path {path!r}")
        files.add(key)
        for depth in range(1, len(parts)):
            directory = "/".join(parts[:depth])
            previous = directories.setdefault(directory.casefold(), directory)
            if previous != directory:
                raise GitError(f"colliding repository path {path!r}")
        _regular(mode, path)
        if not isinstance(content, bytes):
            raise GitError(f"{path!r} must contain bytes")
    if files & directories.keys():
        raise GitError(f"file and directory share path {next(iter(files & directories.keys()))!r}")


def _metadata(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise GitError(f"refusing to follow a link at {path}")
    return info


class Repository:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        result = self._git("rev-parse", "--show-toplevel")
        self._top = Path(os.fsdecode(result.stdout.rstrip(b"\n"))).resolve()
        self._prefix = self.root.relative_to(self._top).as_posix()
        if self._prefix == ".":
            self._prefix = ""
        else:
            self._prefix += "/"

    def _git(
        self, *args: str, data: bytes | None = None, index: Path | None = None,
        allowed: tuple[int, ...] = (0,),
    ) -> subprocess.CompletedProcess[bytes]:
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        env["GIT_NO_REPLACE_OBJECTS"] = "1"
        env["GIT_NO_LAZY_FETCH"] = "1"
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        try:
            result = subprocess.run(
                ["git", "-C", str(getattr(self, "_top", self.root)),
                 "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *args],
                input=data, capture_output=True, env=env, check=False,
            )
        except OSError as exc:
            raise GitError(f"could not run Git {args[0]}: {exc}") from exc
        if result.returncode not in allowed:
            raise GitError(self._git_message(args[0], result.stderr))
        return result

    @staticmethod
    def _git_message(command: str, stderr: bytes) -> str:
        detail = stderr.decode("utf-8", "replace").strip()
        return f"Git {command} failed" + (f": {detail}" if detail else "")

    def resolve(self, ref: str) -> str:
        result = self._git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        return self._oid(result.stdout.strip().decode("ascii"))

    def ref(self, name: str) -> str | None:
        return self.refs(name).get(name)

    def refs(self, prefix: str) -> dict[str, str]:
        output = self._git("for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)",
                           "--", prefix).stdout
        refs = {}
        for record in output.splitlines():
            raw_name, oid, symref = record.split(b"\0")
            name = raw_name.decode("utf-8", "surrogateescape")
            if symref:
                raise GitError(f"expected a direct ref at {name}")
            refs[name] = self._oid(oid.decode("ascii"))
        return refs

    @staticmethod
    def _oid(oid: str) -> str:
        if not _OBJECT_ID.fullmatch(oid):
            raise GitError(f"invalid Git object ID {oid!r}")
        return oid

    def _project_path(self, raw_path: bytes) -> str | None:
        path = raw_path.decode("utf-8", "surrogateescape")
        if not path.startswith(self._prefix):
            return None
        relative = path[len(self._prefix):]
        _path_parts(relative)
        return relative

    def tree(self, revision: str) -> Tree:
        commit = self.resolve(revision)
        records = self._git("ls-tree", "-r", "-z", "--full-tree", commit).stdout
        entries = {}
        for record in records.split(b"\0")[:-1]:
            header, raw_path = record.split(b"\t", 1)
            path = self._project_path(raw_path)
            if path is None:
                continue
            mode, kind, oid = header.split(b" ")
            mode = mode.decode("ascii")
            _regular(mode, path)
            if kind != b"blob" or path in entries:
                raise GitError(f"invalid Git tree entry at {path!r}")
            entries[path] = mode, oid
        blobs = self._blobs(dict.fromkeys(oid for _, oid in entries.values()))
        tree = {path: (mode, blobs[oid]) for path, (mode, oid) in entries.items()}
        _validate_tree(tree)
        return tree

    def _blobs(self, object_ids: Mapping[bytes, None]) -> dict[bytes, bytes]:
        if not object_ids:
            return {}
        output = self._git("cat-file", "--batch", data=b"\n".join(object_ids) + b"\n").stdout
        offset = 0
        blobs = {}
        for oid in object_ids:
            header_end = output.find(b"\n", offset)
            fields = output[offset:header_end].split(b" ")
            if len(fields) != 3 or fields[:2] != [oid, b"blob"] or not fields[2].isdigit():
                raise GitError(f"could not read Git blob {oid.decode('ascii')}")
            end = header_end + 1 + int(fields[2])
            if output[end:end + 1] != b"\n":
                raise GitError(f"truncated Git blob {oid.decode('ascii')}")
            blobs[oid] = output[header_end + 1:end]
            offset = end + 1
        return blobs

    def _index_entries(self) -> dict[str, tuple[str, bytes]]:
        output = self._git("ls-files", "-z", "--stage", "--full-name").stdout
        entries = {}
        for record in output.split(b"\0")[:-1]:
            metadata, raw_path = record.split(b"\t", 1)
            path = self._project_path(raw_path)
            if path is None:
                continue
            raw_mode, oid, stage = metadata.split()
            if stage != b"0":
                raise GitError(f"resolve the Git index conflict at {path!r}")
            mode = raw_mode.decode("ascii")
            _regular(mode, path)
            entries[path] = (mode, oid)
        return entries

    def worktree(self) -> Tree:
        modes = {path: mode for path, (mode, _) in self._index_entries().items()}
        output = self._git("ls-files", "-z", "--others", "--exclude-standard", "--full-name").stdout
        paths = set(modes)
        for raw_path in output.split(b"\0")[:-1]:
            path = self._project_path(raw_path)
            if path is not None:
                paths.add(path)
        tree = {}
        for path in sorted(paths):
            entry = self._working_file(path, modes.get(path), tracked=path in modes)
            if entry is not None:
                tree[path] = entry
        _validate_tree(tree)
        return tree

    def canonical_checkout(self, files: Tree) -> Tree:
        """Use Git bytes for unchanged files rewritten by checkout line endings."""
        head = self.tree("HEAD")
        converted = {
            path: head[path] for path, (mode, content) in files.items()
            if b"\r\n" in content and path in head and files[path] != head[path]
            and (mode, content.replace(b"\r\n", b"\n")) == head[path]
        }
        if not converted:
            return files
        paths = self.run("diff", "--name-only", "-z", "--no-renames", "--no-ext-diff",
                         "--no-textconv", "HEAD", "--")
        changed = {self._project_path(path) for path in paths.split(b"\0")[:-1]}
        return {**files, **{path: blob for path, blob in converted.items() if path not in changed}}

    def _working_file(
        self, relative: str, index_mode: str | None, *,
        removing: set[str] | None = None, replacing_directory: bool = False, tracked: bool = False,
    ) -> tuple[str, bytes] | None:
        path = self.root
        parts = _path_parts(relative)
        for position, part in enumerate(parts):
            path /= part
            info = _metadata(path)
            if info is None:
                return None
            if position < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                if tracked and stat.S_ISREG(info.st_mode):
                    return None
                if removing is not None and "/".join(parts[:position + 1]) in removing:
                    return None
                raise GitError(f"expected a directory at {path}")
        if stat.S_ISDIR(info.st_mode) and tracked:
            return None
        if stat.S_ISDIR(info.st_mode) and replacing_directory:
            self._check_directory_removal(path, removing or set())
            return None
        if not stat.S_ISREG(info.st_mode):
            raise GitError(f"{relative!r} must be a regular file")
        if os.name == "nt":
            mode = index_mode or "100644"
        else:
            mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise GitError(f"working file changed at {relative!r}")
            content = stream.read()
            after = os.fstat(stream.fileno())
        if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise GitError(f"working file changed at {relative!r}")
        return mode, content

    def commit(self, tree: Tree, parent: str | None, message: str) -> str:
        if self._prefix:
            raise GitError("creating a complete commit requires the Git repository root")
        _validate_tree(tree)
        parent_args = ("-p", self.resolve(parent)) if parent is not None else ()
        with tempfile.TemporaryDirectory(prefix="factory-index-") as directory:
            index = Path(directory) / "index"
            self._git("read-tree", "--empty", index=index)
            entries = []
            blobs: dict[bytes, bytes] = {}
            for path, (mode, content) in tree.items():
                if content not in blobs:
                    blobs[content] = self._git("hash-object", "-w", "--stdin", data=content).stdout.strip()
                entries.append(mode.encode() + b" " + blobs[content] + b"\t"
                               + path.encode("utf-8", "surrogateescape") + b"\0")
            if entries:
                self._git("update-index", "-z", "--index-info", data=b"".join(entries), index=index)
            tree_id = self._git("write-tree", index=index).stdout.strip().decode("ascii")
        commit = self._git("commit-tree", tree_id, *parent_args, "-F", "-", data=message.encode("utf-8"))
        return self._oid(commit.stdout.strip().decode("ascii"))

    def run(self, *args: str, input: bytes | None = None) -> bytes:
        return self._git(*args, data=input).stdout

    def update(
        self, updates: Mapping[str, tuple[str | None, str | None]],
        verifies: Mapping[str, str | None] | tuple[()] = (),
    ) -> None:
        verifies = dict(verifies)
        if updates.keys() & verifies.keys():
            raise GitError("a ref can be updated or verified once per transaction")
        if not updates and not verifies:
            return
        object_format = self._git("rev-parse", "--show-object-format").stdout.strip()
        zero = b"0" * {b"sha1": 40, b"sha256": 64}[object_format]

        def oid(value: str | None) -> bytes:
            if value is None:
                return zero
            encoded = self._oid(value).encode("ascii")
            if len(encoded) != len(zero) or encoded == zero:
                raise GitError(f"invalid {object_format.decode('ascii')} object ID {value!r}")
            return encoded

        def ref_name(name: str) -> bytes:
            if not name.startswith("refs/") or "\0" in name:
                raise GitError(f"expected a full ref name, got {name!r}")
            self._git("check-ref-format", name)
            symbolic = self._git("symbolic-ref", "--quiet", name, allowed=(0, 1, 128))
            if symbolic.returncode == 0:
                raise GitError(f"expected a direct ref at {name}")
            if symbolic.returncode == 128 and symbolic.stderr:
                raise GitError(self._git_message("symbolic-ref", symbolic.stderr))
            return name.encode("utf-8", "surrogateescape")

        commands = [b"start\0"]
        for name, (new, old) in updates.items():
            commands.append(b"option no-deref\0update " + ref_name(name) + b"\0" +
                            oid(new) + b"\0" + oid(old) + b"\0")
        for name, old in verifies.items():
            commands.append(b"option no-deref\0verify " + ref_name(name) + b"\0" + oid(old) + b"\0")
        commands.append(b"prepare\0commit\0")
        result = self._git("update-ref", "--stdin", "-z", data=b"".join(commands),
                           allowed=(0, 1, 128))
        if result.returncode:
            detail = self._git_message("update-ref", result.stderr)
            if b"cannot lock ref" in result.stderr:
                raise RefConflict(detail)
            raise GitError(detail)

    def ancestor(self, base: str, tip: str) -> bool:
        result = self._git("merge-base", "--is-ancestor", self.resolve(base), self.resolve(tip),
                           allowed=(0, 1))
        return result.returncode == 0

    def current_branch(self) -> str | None:
        result = self._git("symbolic-ref", "--quiet", "HEAD", allowed=(0, 1))
        if result.returncode == 1:
            return None
        return result.stdout.strip().decode("utf-8", "surrogateescape")

    def materialize(self, revision: str, dest: Path | str) -> None:
        commit = self.resolve(revision)
        if self._prefix:
            raise GitError("materializing a complete commit requires the Git repository root")
        destination = Path(dest).absolute()
        content = self.tree(commit)
        info = _metadata(destination)
        if info is not None and (not stat.S_ISDIR(info.st_mode) or any(destination.iterdir())):
            raise GitError(f"checkout destination must be empty: {destination}")
        self._git("worktree", "add", "--detach", "--no-checkout", "--", str(destination), commit)
        checkout = Repository(destination)
        checkout._git("read-tree", commit)
        checkout.write(content, {})

    def _check_directory_removal(self, directory: Path, removing: set[str]) -> None:
        for path in directory.iterdir():
            info = _metadata(path)
            if info is None:
                continue
            if stat.S_ISDIR(info.st_mode):
                self._check_directory_removal(path, removing)
            elif path.relative_to(self.root).as_posix() not in removing:
                raise GitError(f"refusing to overwrite {path}")

    def write(self, tree: Tree, previous: Tree) -> None:
        """Write changed files if they still match the supplied previous snapshot."""
        _validate_tree(tree)
        _validate_tree(previous)
        changed = sorted(path for path in tree.keys() | previous.keys()
                         if tree.get(path) != previous.get(path))
        if not changed:
            return
        index = self._index_entries() if os.name == "nt" else {}
        modes = {path: mode for path, (mode, _) in index.items()}
        removing = set(previous) - tree.keys()
        for relative in changed:
            actual = self._working_file(relative, modes.get(relative), removing=removing,
                                        replacing_directory=relative not in previous)
            if actual != previous.get(relative):
                raise GitError(f"working file changed at {relative!r}")
        applied = []
        try:
            for relative in sorted(removing) + [path for path in changed if path not in removing]:
                old, new = previous.get(relative), tree.get(relative)
                self._write_entry(relative, modes.get(relative), old, new)
                applied.append((relative, old, new))
            if os.name == "nt":
                self._write_index_modes(tree, changed, removing, index)
        except (GitError, OSError) as exc:
            conflicts = []
            for relative, old, new in reversed(applied):
                index_mode = modes.get(relative)
                if os.name == "nt" and new is not None:
                    new = (index_mode or "100644", new[1])
                try:
                    self._write_entry(relative, index_mode, new, old)
                except (GitError, OSError):
                    conflicts.append(relative)
            if conflicts:
                raise GitError(f"{exc}. Could not restore {', '.join(conflicts)}") from exc
            raise

    def _write_index_modes(
        self, tree: Tree, changed: list[str], removing: set[str],
        original: dict[str, tuple[str, bytes]],
    ) -> None:
        updates = []
        replaced = set()
        for path in changed:
            if path not in tree:
                continue
            mode, content = tree[path]
            old_mode, oid = original.get(path, ("100644", b""))
            if mode == old_mode:
                continue
            if not oid:
                oid = self._git("hash-object", "-w", "--stdin", data=content).stdout.strip()
            replaced.update(
                indexed for indexed in original
                if indexed.startswith(path + "/") or path.startswith(indexed + "/")
            )
            name = (self._prefix + path).encode("utf-8", "surrogateescape")
            updates.append(mode.encode() + b" " + oid + b"\t" + name + b"\0")
        if updates:
            if replaced - removing:
                raise GitError("executable mode changes would replace unrelated index entries")
            current = self._index_entries()
            if any(current.get(path) != original.get(path) for path in changed):
                raise GitError("the Git index changed during the worktree write")
            deleted = [
                b"0 " + b"0" * len(original[path][1]) + b"\t"
                + (self._prefix + path).encode("utf-8", "surrogateescape") + b"\0"
                for path in sorted(replaced)
            ]
            self._git("update-index", "-z", "--index-info", data=b"".join(deleted + updates))

    def _write_entry(
        self, relative: str, index_mode: str | None,
        old: tuple[str, bytes] | None, new: tuple[str, bytes] | None,
    ) -> None:
        target = self.root / relative
        if self._working_file(relative, index_mode, replacing_directory=old is None) != old:
            raise GitError(f"working file changed at {relative!r}")
        if new is None:
            target.unlink()
            return
        if old is None and target.is_dir():
            for directory, _, _ in os.walk(target, topdown=False, followlinks=False):
                Path(directory).rmdir()
        target.parent.mkdir(parents=True, exist_ok=True)
        mode, content = new
        stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(content)
            if os.name != "nt":
                temporary.chmod(0o755 if mode == "100755" else 0o644)
            if self._working_file(relative, index_mode) != old:
                raise GitError(f"working file changed at {relative!r}")
            if old is None:
                os.link(temporary, target)
            else:
                temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
