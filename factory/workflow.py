"""Versioned submission, review and acceptance backed by Git references."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from . import proposal_state as project
from .git_store import GitError, RefConflict, Repository
from .model import FactoryError

DEFAULT_ACCEPTED = "refs/heads/main"
CONTROL = "refs/heads/factory/"
RECORD = "review.json"
FULL_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class Workflow:
    def __init__(self, path: Path, accepted: str = DEFAULT_ACCEPTED):
        self.repo = Repository(path)
        self.accepted = accepted
        self.tracking: str | None = None
        if not accepted.startswith("refs/heads/") or accepted.startswith(CONTROL):
            raise FactoryError("the accepted reference must be a branch outside the factory control namespace")
        self.repo.run("check-ref-format", accepted)

    def head(self) -> str:
        value = self._ref(self.accepted)
        if value is None and self.tracking is None:
            value = self.repo.ref(self.accepted.replace("refs/heads/", "refs/remotes/origin/", 1))
        if value is None:
            raise FactoryError("commit the initial project to the accepted branch first")
        return value

    def _tracked(self, ref: str) -> str:
        return ref if self.tracking is None else ref.replace("refs/heads/", self.tracking, 1)

    def _ref(self, ref: str) -> str | None:
        return self.repo.ref(self._tracked(ref))

    def _refs(self, prefix: str) -> dict[str, str]:
        tracked = self._tracked(prefix)
        return {prefix + name.removeprefix(tracked): oid for name, oid in self.repo.refs(tracked).items()}

    def _update(self, updates) -> None:
        self.repo.update({self._tracked(ref): versions for ref, versions in updates.items()})

    def read_from(self, remote: str) -> None:
        """Refresh remote-tracking refs without writing to local branches."""
        self.repo.run("remote", "get-url", "--", remote)
        prefix = f"refs/remotes/{remote}/"
        self.repo.run("check-ref-format", f"{prefix}accepted")
        self._fetch(remote, prefix)
        self.tracking = prefix

    def _submission_ref(self, revision: str) -> str:
        if not isinstance(revision, str) or not FULL_SHA.fullmatch(revision):
            raise FactoryError("a proposal revision must be the full submitted commit ID")
        return f"{CONTROL}submissions/{revision}"

    @staticmethod
    def _active_ref(draft) -> str:
        handle = draft["id"]
        if not isinstance(handle, str) or not NAME.fullmatch(handle):
            raise FactoryError("proposal identity must be lowercase words joined by hyphens")
        return f"{CONTROL}proposals/{handle}"

    def _review_ref(self, revision: str) -> str:
        return f"{CONTROL}reviews/{revision}"

    def _applied_ref(self, revision: str) -> str:
        return f"{CONTROL}applied/{revision}"

    def _active(self, ref: str) -> tuple[str | None, str | None]:
        pointer = self._ref(ref)
        return (None, None) if pointer is None else (pointer, self._record(pointer)["revision"])

    def _require_active(self, draft, revision: str) -> tuple[str, str]:
        ref = self._active_ref(draft)
        pointer, active = self._active(ref)
        if pointer is None or active != revision:
            raise FactoryError("the version is no longer an active proposal")
        return ref, pointer

    def _base(self, reference: str) -> str:
        revision = self.repo.resolve(reference)
        submission = self._submission_ref(revision)
        saved = self._ref(submission)
        if saved is None and self.tracking is None:
            saved = self.repo.ref(submission.replace("refs/heads/", "refs/remotes/origin/", 1))
        if saved == revision or self.repo.ancestor(revision, self.head()):
            return revision
        raise FactoryError("starting revision must be accepted source or an exact submitted proposal")

    def _clean(self) -> None:
        if self.repo.run("status", "--porcelain", "--untracked-files=normal").strip():
            raise FactoryError("commit or set aside working-copy changes before changing its base")

    def _proposal(self, revision: str, *, active: bool = False):
        reference = self._submission_ref(revision)
        if self._ref(reference) != revision:
            raise FactoryError("unknown submitted revision")
        draft = project.read_draft(self.repo.tree(revision))
        if active:
            self._require_active(draft, revision)
        return draft

    def _plan(self, revision: str, draft):
        base = self._base(draft["base"])
        return project.validate(self.repo.tree(base), self.repo.tree(revision), draft)

    def start(self, name: str, base: str | None = None, replaces: str | None = None) -> dict:
        if not NAME.fullmatch(name):
            raise FactoryError("change name must be lowercase words joined by hyphens")
        self._clean()
        if replaces:
            previous = self._proposal(replaces, active=True)
            if base:
                source = self._base(base)
                draft = project.make_draft(previous["id"], source, replaces=replaces)
            else:
                source = replaces
                draft = deepcopy(previous)
                draft["replaces"] = replaces
        else:
            source = self._base(base) if base else self.head()
            draft = project.make_draft(f"{name}-{uuid4().hex}", source)
        branch = f"change/{name}-{uuid4().hex[:12]}"
        self.repo.run("-c", "core.autocrlf=false", "switch", "-c", branch, source)
        before = self.repo.worktree()
        after = {**before, project.DRAFT: ("100644", project.draft_bytes(draft))}
        self.repo.write(after, before)
        return {"branch": branch, "id": draft["id"], "base": draft["base"]}

    def prepare(self):
        disk = self.repo.worktree()
        before = self.repo.canonical_checkout(disk)
        draft = project.read_draft(before)
        start = self.repo.tree(self._base(draft["base"]))
        result = project.prepare(start, before, draft, strict=False)
        tree = {**result.tree, project.DRAFT: before[project.DRAFT]}
        self._write_worktree(tree, disk, before)
        return result.changes, list(result.pending)

    def _write_worktree(self, tree, disk, before):
        desired = {path: disk[path] if path in disk and blob == before.get(path) else blob
                   for path, blob in tree.items()}
        self.repo.write(desired, disk)

    def validate(self, *, proposal: bool = False):
        candidate = (self.repo.tree("HEAD") if proposal
                     else self.repo.canonical_checkout(self.repo.worktree()))
        if project.DRAFT not in candidate and not proposal:
            project.validate_snapshot(candidate)
            return []
        draft = project.read_draft(candidate)
        base = self.repo.tree(self._base(draft["base"]))
        return project.validate(base, candidate, draft).changes

    def _remote_refs(self, remote: str) -> dict[str, str]:
        output = self.repo.run("ls-remote", "--heads", "--", remote, self.accepted, f"{CONTROL}*")
        return {name: oid for oid, name in (line.split("\t", 1) for line in output.decode().splitlines())}

    def _fetch(self, remote: str, prefix: str) -> None:
        accepted = self.accepted.replace("refs/heads/", prefix, 1)
        control = CONTROL.replace("refs/heads/", prefix, 1)
        self.repo.run(
            "fetch", "--atomic", "--prune", "--no-tags", "--no-write-fetch-head", "--refmap=", "--", remote,
            f"+{self.accepted}:{accepted}", f"+{CONTROL}*:{control}*",
        )

    def _local_refs(self) -> dict[str, str]:
        return {self.accepted: self.head(), **self._refs(CONTROL)}

    def _external(self, remote, operation):
        """Publish the local transaction with explicit leases and recheck a winning write."""
        if self.tracking is not None:
            raise FactoryError("cannot publish from a read-only remote view")
        if remote is None:
            return operation()
        self.tracking = f"refs/factory/transaction/{uuid4().hex}/"
        try:
            for attempt in range(3):
                self._fetch(remote, self.tracking)
                previous = self._local_refs()
                result = operation()
                current = self._local_refs()
                edited = sorted(ref for ref in previous.keys() | current.keys()
                                if previous.get(ref) != current.get(ref))
                if not edited:
                    return result
                specs = [f"{current.get(ref, '')}:{ref}" for ref in edited]
                leases = [f"--force-with-lease={ref}:{previous.get(ref, '')}" for ref in edited]
                try:
                    self.repo.run("push", "--atomic", *leases, "--", remote, *specs)
                    return result
                except GitError:
                    observed = self._remote_refs(remote)
                    if attempt == 2 or not any(previous.get(ref) != observed.get(ref) for ref in edited):
                        raise
            raise AssertionError("bounded remote transaction loop")
        finally:
            refs = self.repo.refs(self.tracking)
            self.tracking = None
            self.repo.update({ref: (None, oid) for ref, oid in refs.items()})

    def submit(self, revision: str = "HEAD", *, remote: str | None = None) -> dict:
        revision = self.repo.resolve(revision)
        return self._external(remote, lambda: self._submit(revision))

    def _submit(self, revision: str) -> dict:
        draft = project.read_draft(self.repo.tree(revision))
        submission_ref = self._submission_ref(revision)
        active_ref = self._active_ref(draft)
        pointer, active = self._active(active_ref)
        if active == revision and self._ref(submission_ref) == revision:
            return {"revision": revision, "id": draft["id"]}
        if self._ref(submission_ref) is not None:
            raise FactoryError("this exact revision has already been submitted")
        if active != draft.get("replaces"):
            raise FactoryError("replacement must identify the active revision of the same proposal")
        self._plan(revision, draft)
        entry = self._record_commit(self._empty_review(revision), pointer or revision, "Register proposal")
        self._update({submission_ref: (revision, None), active_ref: (entry, pointer)})
        return {"revision": revision, "id": draft["id"]}

    @staticmethod
    def _empty_review(revision):
        return {"revision": revision, "whole": None, "items": {}}

    def _record(self, commit: str) -> dict:
        try:
            record = json.loads(self.repo.tree(commit)[RECORD][1])
            if not FULL_SHA.fullmatch(record["revision"]) or not isinstance(record["items"], dict):
                raise ValueError("invalid review record")
        except (KeyError, TypeError, ValueError) as error:
            raise FactoryError("invalid review record") from error
        return record

    def _review_record(self, revision: str) -> tuple[str | None, dict]:
        commit = self._ref(self._review_ref(revision))
        if commit is None:
            return None, self._empty_review(revision)
        record = self._record(commit)
        if record["revision"] != revision:
            raise FactoryError("review record identity does not match the proposal")
        return commit, record

    def review(self, revision: str, decision: str, *, item: str | None = None, actor: str = "",
               remote: str | None = None) -> dict:
        if decision not in {"approve", "deny"}:
            raise FactoryError("a review decision must be approve or deny")
        return self._external(remote, lambda: self._review(revision, decision, item, actor))

    def _review(self, revision: str, decision: str, item: str | None, actor: str) -> dict:
        draft = self._proposal(revision)
        active_ref, pointer = self._require_active(draft, revision)
        changed = {row["key"] for row in self._plan(revision, draft).changes}
        if item is not None and item not in changed:
            raise FactoryError("review item is outside this revision's changes")
        ref = self._review_ref(revision)
        prior, record = self._review_record(revision)
        if item is None:
            record["items"] = dict.fromkeys(sorted(changed), decision)
            record["whole"] = decision
        else:
            record["items"][item] = decision
            record["whole"] = None
        record["actor"] = actor
        commit = self._record_commit(record, pointer, "Record proposal review")
        self._update({ref: (commit, prior), active_ref: (commit, pointer)})
        return record

    def _record_commit(self, record, parent, message):
        data = (json.dumps(record, sort_keys=True, indent=2) + "\n").encode()
        return self.repo.commit({RECORD: ("100644", data)}, parent, message)

    def proposals(self) -> list:
        rows = []
        for pointer in self._refs(f"{CONTROL}proposals/").values():
            revision = self._record(pointer)["revision"]
            draft = self._proposal(revision)
            _, record = self._review_record(revision)
            rows.append({"id": draft["id"], "revision": revision, "purpose": draft["purpose"],
                         "base": draft["base"], "whole": record["whole"], "items": record["items"]})
        return sorted(rows, key=lambda row: row["id"])

    def catalog(self, reference: str | None = None, *, kind=None, identity=None, iteration=None, connection=None):
        revision = self._base(reference) if reference else self.head()
        view = project.catalog(self.repo.tree(revision))
        if any(value is not None for value in (kind, identity, iteration, connection)):
            links = view["relationships"]
            connected = {name for row in links.values()
                         if connection in {row["source"], row["target"]}
                         for name in (row["source"], row["target"])} if connection else set()
            for group in ("objects", "relationships"):
                view[group] = {
                    name: row for name, row in view[group].items()
                    if (kind is None or row["kind"] == kind)
                    and (identity is None or identity in {name, row["key"]})
                    and (iteration is None or row["iteration"] == iteration)
                    and (connection is None or (
                        name in connected if group == "objects" else connection in {row["source"], row["target"]}
                    ))
                }
        return view

    def inspect(self, revision: str) -> dict:
        draft = self._proposal(revision)
        plan = self._plan(revision, draft)
        _, review = self._review_record(revision)
        before = project.catalog(self.repo.tree(draft["base"]))
        after = project.catalog(plan.tree)

        def item(state, key):
            category, name = key.split("/", 1)
            return state["objects" if category == "object" else "relationships"].get(name)

        changes = [{**change, "before_state": item(before, change["key"]),
                    "after_state": item(after, change["key"])} for change in plan.changes]
        difference = self.repo.run("diff", "--binary", "--no-ext-diff", "--no-textconv",
                                   draft["base"], revision, "--").decode("utf-8", "replace")
        return {"revision": revision, "purpose": draft["purpose"], "base": draft["base"],
                "requires": draft["requires"], "changes": changes, "diff": difference, "review": review}

    def checkout(self, reference: str, destination: Path) -> str:
        revision = self._base(reference)
        self.repo.materialize(revision, destination)
        return revision

    def take(self, revision: str, items: list[str] | None = None):
        self._clean()
        base = self._base("HEAD")
        proposal = self._proposal(revision)
        approved = self._plan(revision, proposal)
        selected = set(items) if items is not None else None
        if items is not None and len(selected) != len(items):
            raise FactoryError("selected items must be unique")
        target = self.repo.tree(base)
        combined = project.combine(target, approved, selected)
        draft = deepcopy(proposal)
        draft.update(id=f"reuse-{uuid4().hex}", base=base, purpose=f"Reuse {proposal['purpose']}")
        draft.pop("replaces", None)
        if selected is not None:
            draft["objects"] = {k: v for k, v in draft["objects"].items() if f"object/{k}" in selected}
            draft["relationships"] = {k: v for k, v in draft["relationships"].items()
                                      if f"relationship/{k}" in selected}
        # Generate the local migration under the new draft's independent identity.
        authored = {path: blob for path, blob in (target | combined.authored).items() if blob is not None}
        prepared = project.prepare(target, authored, draft)
        worktree = {**prepared.tree, project.DRAFT: ("100644", project.draft_bytes(draft))}
        self._write_worktree(worktree, self.repo.worktree(), target)
        return prepared.changes

    def accept(self, revision: str, *, remote: str | None = None) -> dict:
        if remote is None and self.repo.current_branch() == self.accepted:
            raise FactoryError("apply from a detached checkout or a separate branch")
        return self._external(remote, lambda: self._accept(revision))

    def _accept(self, revision: str) -> dict:
        already = self._ref(self._applied_ref(revision)) if self._ref(self._submission_ref(revision)) else None
        if already:
            return {"revision": revision, "accepted": already}
        draft = self._proposal(revision)
        active, pointer = self._require_active(draft, revision)
        commit, review = self._review_record(revision)
        approved = self._plan(revision, draft)
        if review["whole"] != "approve" or any(
            review["items"].get(change["key"]) != "approve" for change in approved.changes
        ):
            raise FactoryError("application requires whole-proposal approval for this exact revision")
        for attempt in range(3):
            head = self.head()
            current = project.combine(self.repo.tree(head), approved)
            tree = project.archive(current.tree, current.draft)
            accepted = self.repo.commit(tree, head, f"Accept factory proposal {draft['id']}")
            applied_review = {**review, "accepted": accepted}
            review_commit = self._record_commit(applied_review, commit, "Record proposal application")
            try:
                self._update({
                    self.accepted: (accepted, head),
                    active: (None, pointer),
                    self._review_ref(revision): (review_commit, commit),
                    self._applied_ref(revision): (accepted, None),
                })
            except RefConflict:
                if attempt == 2 or self.head() == head or self._ref(active) != pointer \
                   or self._ref(self._review_ref(revision)) != commit:
                    raise
            else:
                return {"revision": revision, "accepted": accepted}
        raise AssertionError("bounded acceptance loop")
