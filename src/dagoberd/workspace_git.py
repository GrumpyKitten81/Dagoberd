from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import tomllib
from contextlib import closing
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from dagoberd.config import load_config
from dagoberd.workspaces import (
    IGNORE_RULES,
    WorkspaceRegistry,
    atomic_text,
    storage_paths,
    workspace_operation,
)


def adopt_git(registry: WorkspaceRegistry, selector: str, *, yes: bool) -> dict[str, Any]:
    if not yes:
        raise ValueError("Adding local Git requires confirmation with --yes")
    loaded = registry.load(selector)
    root = loaded.project_path.parent
    with workspace_operation(loaded, registry, exclusive=True):
        if not (root / ".git").exists():
            git(root, "init", "--initial-branch=main", "--template=")
        service = WorkspaceGit(registry, selector)
        ignore = root / ".gitignore"
        content = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
        missing = [rule for rule in IGNORE_RULES if rule not in content.splitlines()]
        if missing:
            atomic_text(ignore, content.rstrip() + "\n" + "\n".join(missing) + "\n")
        return service.status()


def validate_remote(remote: str) -> str:
    if not remote or remote.startswith("-") or "\n" in remote or "\r" in remote:
        raise ValueError("Invalid Git remote")
    if "://" in remote:
        parsed = urlsplit(remote)
        if parsed.scheme not in {"https", "ssh", "file"}:
            raise ValueError("Use an HTTPS, SSH or local Git remote")
        if (
            parsed.password
            or parsed.query
            or parsed.fragment
            or (parsed.scheme == "https" and parsed.username)
        ):
            raise ValueError("Git remote URLs must not contain credentials, queries or fragments")
    elif "::" in remote:
        raise ValueError("External Git remote helpers are unavailable")
    return remote


def remote_label(remote: str) -> str:
    if "://" not in remote:
        return remote
    parsed = urlsplit(remote)
    return urlunsplit((parsed.scheme, parsed.hostname or "", parsed.path, "", ""))


def _machine_local(path: Path) -> bool:
    return any(
        part.startswith((".env", ".account-"))
        or ".local.toml" in part
        or part in {".git", ".dagoberd", "workspaces.toml"}
        or part.endswith((".lock", "-wal", "-shm", "-journal", ".pem", ".key"))
        for part in (name.lower() for name in path.parts)
    )


def git(root: Path, *arguments: str, check: bool = True, output: IO[bytes] | None = None) -> str:
    executable = shutil.which("git")
    if executable is None:
        raise ValueError("Git is not installed; local workspace operations remain available")
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    for key in list(environment):
        if key.startswith("GIT_") and key not in {
            "GIT_TERMINAL_PROMPT",
            "GIT_OPTIONAL_LOCKS",
            "GIT_SSH",
            "GIT_SSH_COMMAND",
        }:
            del environment[key]
    filter_options: list[str] = []
    if arguments:
        configured = subprocess.run(
            [
                executable,
                "-C",
                str(root),
                "config",
                "--name-only",
                "--get-regexp",
                r"^filter\..*\.(clean|smudge|process|required)$",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env=environment,
        )
        drivers = {key.rsplit(".", 1)[0] for key in configured.stdout.splitlines()}
        for driver in sorted(drivers):
            for option in ("clean", "smudge", "process"):
                filter_options.extend(["-c", f"{driver}.{option}="])
            filter_options.extend(["-c", f"{driver}.required=false"])
    result = subprocess.run(
        [
            executable,
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "submodule.recurse=false",
            "-c",
            "fetch.recurseSubmodules=false",
            *filter_options,
            "-C",
            str(root),
            *arguments,
        ],
        stdout=output if output is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env=environment,
    )
    if check and result.returncode:
        raise ValueError("Git operation failed; inspect the repository locally")
    return (result.stdout or "").rstrip("\n")


def clone_workspace(
    registry: WorkspaceRegistry,
    name: str,
    remote: str,
    destination: str,
    *,
    cloud_root: str | None = None,
) -> dict[str, Any]:
    validate_remote(remote)
    target = Path(destination).resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("Clone destination must be a new or empty directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    git(target.parent, "clone", "--", remote, str(target))
    return registry.initialize(name, target, cloud_root=cloud_root)


class WorkspaceGit:
    def __init__(self, registry: WorkspaceRegistry, selector: str) -> None:
        self.registry = registry
        self.entry = registry.entry(selector)
        self.loaded = registry.load(selector)
        self.root = self.loaded.project_path.parent.resolve()
        if Path(git(self.root, "rev-parse", "--show-toplevel")).resolve() != self.root:
            raise ValueError("Workspace configuration must be at the repository root")

    def _remote(self) -> str:
        value = git(self.root, "remote", "get-url", "origin", check=False)
        return validate_remote(value) if value else ""

    def configure_remote(self, remote: str | None, *, yes: bool) -> dict[str, Any]:
        if not yes:
            raise ValueError("Changing the optional remote requires confirmation with --yes")
        value = validate_remote(remote) if remote else None
        with workspace_operation(self.loaded, self.registry, exclusive=True):
            existing = self._remote()
            if value:
                git(self.root, "remote", "set-url" if existing else "add", "origin", value)
            elif existing:
                git(self.root, "remote", "remove", "origin")
            from dagoberd.workspace_lock import file_lock

            with file_lock(self.registry.path.with_suffix(".lock"), exclusive=True):
                data = self.registry.read()
                for entry in data.workspaces:
                    if entry.id == self.entry.id:
                        entry.private_remote = None
                self.registry._write(data)
            return self.status()

    def trust(self, *, yes: bool) -> dict[str, Any]:
        if not yes:
            raise ValueError("Confirm that origin is a private repository with --yes")
        remote = self._remote()
        if not remote:
            raise ValueError("No origin configured; local Git needs no remote")
        from dagoberd.workspace_lock import file_lock

        with file_lock(self.registry.path.with_suffix(".lock"), exclusive=True):
            data = self.registry.read()
            for entry in data.workspaces:
                if entry.id == self.entry.id:
                    entry.private_remote = hashlib.sha256(remote.encode()).hexdigest()
            self.registry._write(data)
        return {"workspace_id": self.entry.id, "private_origin": remote_label(remote)}

    def status(self) -> dict[str, Any]:
        return {
            "workspace_id": self.entry.id,
            "branch": git(self.root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False),
            "head": git(self.root, "rev-parse", "--verify", "HEAD", check=False),
            "origin": remote_label(self._remote()),
            "changes": git(self.root, "status", "--short"),
        }

    def _files(self, files: list[str]) -> list[str]:
        normalized = []
        for value in files:
            path = Path(value)
            if path.is_absolute() or ".." in path.parts or not path.parts:
                raise ValueError("Select individual repository-relative files")
            target = self.root / path
            if _machine_local(path):
                raise ValueError("Secrets, local settings and runtime files cannot be committed")
            if target.is_symlink() or not target.resolve().is_relative_to(self.root):
                raise ValueError("Selected file escapes the workspace repository")
            if target.exists() and not target.is_file():
                raise ValueError("Select individual files, not directories")
            if target.exists():
                content = target.read_bytes()
                if re.search(rb"-----BEGIN (?:[A-Z ]*PRIVATE KEY)-----", content):
                    raise ValueError("Selected file contains a private key")
            normalized.append(path.as_posix())
        return sorted(set(normalized))

    def _checkpoint(self, files: list[str]) -> None:
        database = self.loaded.config.database.path.resolve()
        if (
            not database.is_relative_to(self.root)
            or database.relative_to(self.root).as_posix() not in files
        ):
            return
        if not database.is_file():
            raise ValueError("Selected ledger does not exist")
        connection = sqlite3.connect(database, timeout=0)
        try:
            if connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ValueError("Ledger has active database readers or writers")
            if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Ledger integrity check failed")
        finally:
            connection.close()

    def _checked_pull(self, head: str, upstream: str) -> list[str]:
        if not upstream or git(self.root, "merge-base", head, upstream, check=False) != head:
            raise ValueError("Pull requires a fast-forward from the current revision")
        files = git(
            self.root,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-only",
            "-z",
            head,
            upstream,
        ).split("\0")
        files = sorted(filter(None, files))
        if any(_machine_local(Path(path)) for path in files):
            raise ValueError("Incoming revision changes secrets, local settings or runtime files")
        configuration = self.loaded.project_path.relative_to(self.root).as_posix()
        if configuration in files:
            self._require_pull_file(upstream, configuration)
            incoming = git(self.root, "show", "--no-textconv", f"{upstream}:{configuration}")
            project = tomllib.loads(incoming)
            identity = project.get("workspace")
            if not isinstance(identity, dict) or str(identity.get("id")) != self.entry.id:
                raise ValueError("Incoming revision changes the registered workspace identity")
            candidate = load_config(
                self.loaded.project_path, project_data=project, use_environment=False
            )
            if str(candidate.config.workspace.id) != self.entry.id:
                raise ValueError("Incoming configuration changes the registered workspace identity")
            self.registry.validate(candidate)
            if storage_paths(candidate) != storage_paths(self.loaded):
                raise ValueError("Incoming configuration changes workspace storage paths")
        database = self.loaded.config.database.path.resolve()
        if database.is_relative_to(self.root):
            relative = database.relative_to(self.root).as_posix()
            if relative in files:
                wal = database.with_name(f"{database.name}-wal")
                journal = database.with_name(f"{database.name}-journal")
                if any(path.is_file() and path.stat().st_size for path in (wal, journal)):
                    raise ValueError(
                        "Close ledger connections and resolve pending SQLite changes before pulling"
                    )
                self._require_pull_file(upstream, relative)
                self._verify_pull_database(upstream, relative)
        return files

    def _require_pull_file(self, revision: str, path: str) -> None:
        entry = git(self.root, "--literal-pathspecs", "ls-tree", revision, "--", path)
        if not entry.startswith(("100644 blob ", "100755 blob ")):
            raise ValueError(
                "Incoming revision must retain workspace configuration and ledger files"
            )

    def _verify_pull_database(self, revision: str, relative: str) -> None:
        with tempfile.TemporaryDirectory(prefix="dagoberd-git-pull-") as directory:
            candidate = Path(directory) / "ledger.db"
            with candidate.open("wb") as stream:
                git(self.root, "show", "--no-textconv", f"{revision}:{relative}", output=stream)
            try:
                with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
                    check = conn.execute("PRAGMA quick_check").fetchone()
                    identity = conn.execute(
                        "SELECT workspace_id FROM ledger_workspace_identity WHERE singleton=1"
                    ).fetchone()
                    if check != ("ok",) or identity != (self.entry.id,):
                        raise ValueError(
                            "Incoming ledger failed integrity or workspace identity validation"
                        )
            except sqlite3.Error as error:
                raise ValueError("Incoming revision has no valid workspace ledger") from error

    def _snapshot(self, action: str, files: list[str], message: str) -> dict[str, Any]:
        remote = self._remote()
        if action in {"pull", "push"} and not remote:
            raise ValueError("This Git action requires an origin; local commits do not")
        if (
            action in {"commit", "push"}
            and remote
            and self.registry.entry(self.entry.id).private_remote
            != hashlib.sha256(remote.encode()).hexdigest()
        ):
            raise ValueError("Confirm the private origin with workspaces git trust --yes first")
        branch = git(self.root, "symbolic-ref", "--quiet", "--short", "HEAD")
        if not branch:
            raise ValueError("Git action requires a named branch")
        if action == "pull" and git(self.root, "status", "--porcelain"):
            raise ValueError("Pull requires a clean working tree")
        head = git(self.root, "rev-parse", "--verify", "HEAD", check=False)
        upstream = git(self.root, "rev-parse", "--verify", "@{upstream}", check=False)
        if action == "pull" and (
            git(self.root, "config", "--get", f"branch.{branch}.remote", check=False) != "origin"
            or not upstream
        ):
            raise ValueError("Pull requires an upstream branch on origin")
        staged = git(
            self.root, "diff", "--no-ext-diff", "--no-textconv", "--cached", "--name-only", "-z"
        ).split("\0")
        if action == "commit" and set(filter(None, staged)) - set(files):
            raise ValueError("Staged changes must all be selected in the preview")
        snapshot = {
            "workspace_id": self.entry.id,
            "action": action,
            "files": files,
            "message": message,
            "branch": branch,
            "origin": remote_label(remote),
            "remote_hash": hashlib.sha256(remote.encode()).hexdigest(),
            "head": head,
            "index": hashlib.sha256(
                git(
                    self.root, "diff", "--no-ext-diff", "--no-textconv", "--cached", "--binary"
                ).encode()
            ).hexdigest(),
            "upstream": upstream,
            "status": git(self.root, "status", "--porcelain", "-z"),
            "contents": {
                file: hashlib.sha256((self.root / file).read_bytes()).hexdigest()
                if (self.root / file).is_file()
                else None
                for file in files
            },
        }
        if action == "pull":
            snapshot["incoming_files"] = self._checked_pull(head, upstream)
        return snapshot

    def preview(
        self, action: str, files: list[str] | None = None, message: str = ""
    ) -> dict[str, Any]:
        if action not in {"pull", "commit", "push"}:
            raise ValueError("Unknown Git action")
        selected = self._files(files or [])
        if action == "commit" and (not selected or not message.strip()):
            raise ValueError("Commit requires selected files and a message")
        with workspace_operation(self.loaded, self.registry, exclusive=True):
            self._checkpoint(selected)
            if action == "pull":
                git(self.root, "fetch", "origin")
            payload = self._snapshot(action, selected, message)
            fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            identifier = str(uuid4())
            atomic_text(
                self.registry.path.parent / "git-previews" / f"{identifier}.json",
                json.dumps({"payload": payload, "fingerprint": fingerprint}),
            )
            result = {
                "preview_id": identifier,
                "fingerprint": fingerprint,
                **{
                    key: payload[key]
                    for key in (
                        "workspace_id",
                        "action",
                        "files",
                        "message",
                        "branch",
                        "origin",
                        "head",
                    )
                },
            }
            if action == "pull":
                result.update(upstream=payload["upstream"], files=payload["incoming_files"])
            return result

    def run(self, preview_id: str, fingerprint: str, *, yes: bool) -> dict[str, Any]:
        if not yes:
            raise ValueError("Git execution requires local confirmation with --yes")
        from uuid import UUID

        path = self.registry.path.parent / "git-previews" / f"{UUID(preview_id)}.json"
        preview = json.loads(path.read_text(encoding="utf-8"))
        payload = preview["payload"]
        if payload["workspace_id"] != self.entry.id:
            raise ValueError("Git preview belongs to another workspace")
        with workspace_operation(self.loaded, self.registry, exclusive=True):
            self._checkpoint(payload["files"])
            if payload["action"] == "pull":
                git(self.root, "fetch", "origin")
            current = self._snapshot(
                payload["action"], self._files(payload["files"]), payload["message"]
            )
            actual = hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest()
            if fingerprint != preview["fingerprint"] or fingerprint != actual:
                raise ValueError("Git state changed; create a new preview")
            path.unlink()
            if payload["action"] == "commit":
                git(self.root, "add", "--", *payload["files"])
                git(self.root, "commit", "-m", payload["message"])
            elif payload["action"] == "pull":
                git(self.root, "merge", "--ff-only", "--no-overwrite-ignore", payload["upstream"])
                self.registry.refresh_storage(self.entry.id)
            else:
                push_url = git(self.root, "remote", "get-url", "--push", "origin")
                if push_url != self._remote():
                    raise ValueError("Push URL differs from the confirmed origin")
                git(self.root, "push", "origin", f"HEAD:refs/heads/{payload['branch']}")
            return self.status()
