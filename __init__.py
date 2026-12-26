from __future__ import annotations

import configparser
import json
import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional


DIRECT_WRITE_TOOLS = frozenset({"write_file", "patch"})
WORKTREE_TOOL = "git_worktree_start"


@dataclass(frozen=True)
class Checkout:
    root: Path
    linked: bool


def _block(message: str) -> dict[str, str]:
    return {"action": "block", "message": "git-worktree-guard: " + message}


def _resolve_path(value: object, base: Optional[Path] = None) -> Optional[Path]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = (base or Path.cwd()) / candidate
        return candidate.resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        # Embedded null bytes raise ValueError; an unknown ~user, and (before
        # Python 3.13) a symlink loop, raise RuntimeError. Callers treat None
        # as "unresolvable" and fail closed.
        return None


def _parents_including(path: Path) -> Iterable[Path]:
    yield path
    yield from path.parents


def _git_root(path: Path) -> Optional[Path]:
    start = path if path.is_dir() else path.parent
    for candidate in _parents_including(start):
        if (candidate / ".git").exists():
            return candidate
    return None


def _git_stdout(root: Path, *args: str) -> Optional[str]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            check=False,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _checkout_for(path: Path) -> Optional[Checkout]:
    root = _git_root(path)
    if root is None:
        return None
    git_dir = _git_stdout(root, "rev-parse", "--git-dir")
    common_dir = _git_stdout(root, "rev-parse", "--git-common-dir")
    if not git_dir or not common_dir:
        return Checkout(root=root, linked=False)
    resolved_git_dir = _resolve_path(git_dir, root)
    resolved_common_dir = _resolve_path(common_dir, root)
    if resolved_git_dir is None or resolved_common_dir is None:
        return Checkout(root=root, linked=False)
    return Checkout(root=root, linked=resolved_git_dir != resolved_common_dir)


def _classify_path(path: Path) -> Optional[str]:
    checkout = _checkout_for(path)
    if checkout is None or checkout.linked:
        return None
    if (checkout.root / ".git").is_file():
        return "unregistered Git worktree"
    return "primary Git checkout"


def _on_pre_tool_call(tool_name: str = "", args: Any = None, **_: Any) -> Optional[dict[str, Any]]:
    if not isinstance(args, dict) or tool_name not in DIRECT_WRITE_TOOLS:
        return None
    try:
        target = _resolve_path(args.get("path"))
        if target is None:
            return _block("cannot establish a write target; use a dedicated linked worktree.")
        classification = _classify_path(target)
    except Exception:  # a guard that crashes must block, not let the write through
        return _block("could not check the write target; use a dedicated linked worktree.")
    if classification:
        return _block(
            f"refused {tool_name} in {classification} at {target}. "
            "Create a dedicated linked worktree before editing."
        )
    return None


def _origin_url(repo: Path) -> Optional[str]:
    config = repo / ".git" / "config"
    try:
        parser = configparser.RawConfigParser(interpolation=None)
        parser.read(config, encoding="utf-8")
        return parser.get('remote "origin"', "url", fallback=None)
    except (OSError, ValueError):
        return None


def _run_git(repo: Path, args: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "Never",
            "GIT_EDITOR": "true",
            "GIT_PAGER": "cat",
        }
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
        text=True,
        timeout=timeout,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def _remote_base(repo: Path) -> tuple[Optional[str], Optional[str]]:
    for candidate in ("origin/HEAD", "origin/main", "origin/master"):
        result = _run_git(repo, ["rev-parse", "--verify", candidate], timeout=10)
        if result.returncode == 0:
            return candidate, result.stdout.strip()
    return None, None


def git_worktree_start(repo: str, name: str = "") -> dict[str, Any]:
    repo_path = _resolve_path(repo)
    if repo_path is None:
        return {"ok": False, "error": "repo must be a path"}
    checkout = _checkout_for(repo_path)
    if checkout is None or checkout.root != repo_path or checkout.linked:
        return {"ok": False, "error": "repo must be a primary Git checkout root"}
    if not _origin_url(repo_path):
        return {"ok": False, "error": "origin URL not found in repository config"}

    fetch = _run_git(repo_path, ["fetch", "origin", "--prune"])
    if fetch.returncode != 0:
        return {"ok": False, "error": "git fetch origin --prune failed", "detail": fetch.stderr[-1000:]}
    base_ref, base_sha = _remote_base(repo_path)
    if not base_ref or not base_sha:
        return {"ok": False, "error": "no origin default branch found after fetch"}

    clean_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")[:40]
    if not clean_name:
        clean_name = f"task-{uuid.uuid4().hex[:8]}"
    worktrees = repo_path / ".worktrees"
    worktrees.mkdir(parents=True, exist_ok=True)
    target = worktrees / clean_name
    branch = f"hermes/{clean_name}"
    if target.exists():
        return {"ok": False, "error": "worktree path already exists", "path": str(target)}

    added = _run_git(
        repo_path,
        [
            "-c",
            "checkout.workers=8",
            "-c",
            "checkout.thresholdForParallelism=100",
            "worktree",
            "add",
            str(target),
            "-b",
            branch,
            base_sha,
        ],
    )
    if added.returncode != 0:
        return {"ok": False, "error": "git worktree add failed", "detail": added.stderr[-1000:]}

    head = _run_git(target, ["rev-parse", "HEAD"], timeout=10)
    status = _run_git(target, ["status", "--porcelain", "--untracked-files=all"], timeout=10)
    if head.returncode != 0 or head.stdout.strip() != base_sha or status.returncode != 0 or status.stdout.strip():
        return {"ok": False, "error": "created worktree failed clean-base verification", "path": str(target)}
    return {"ok": True, "path": str(target), "branch": branch, "base_ref": base_ref, "base_sha": base_sha}


WORKTREE_SCHEMA = {
    "name": WORKTREE_TOOL,
    "description": "Fetch origin and create a clean linked worktree from the exact remote default-branch SHA.",
    "parameters": {
        "type": "object",
        "properties": {
            "repo": {"type": "string", "description": "Absolute path to a primary Git checkout root."},
            "name": {"type": "string", "description": "Optional unique task name."},
        },
        "required": ["repo"],
    },
}


def _start_handler(args: Any) -> str:
    """Adapt Hermes' mapping-in, JSON-text-out interface to the Git helper."""
    if not isinstance(args, dict):
        return json.dumps({"ok": False, "error": "arguments must be an object"})
    repo, name = args.get("repo"), args.get("name", "")
    if not isinstance(repo, str) or not repo.strip():
        return json.dumps({"ok": False, "error": "repo must be a path"})
    if not isinstance(name, str):
        return json.dumps({"ok": False, "error": "name must be a string"})
    if any(ord(c) < 32 or ord(c) == 127 for value in (repo, name) for c in value):
        return json.dumps({"ok": False, "error": "invalid control character in argument"})
    try:
        result = git_worktree_start(repo, name)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, configparser.Error):
        result = {"ok": False, "error": "worktree bootstrap failed"}
    # Git stderr can contain a remote URL or output from a credential helper.
    return json.dumps({k: v for k, v in result.items() if k != "detail"})


def register(ctx: Any) -> None:
    ctx.register_tool(
        name=WORKTREE_TOOL,
        toolset="git_worktree_guard",
        schema=WORKTREE_SCHEMA,
        handler=_start_handler,
        description=WORKTREE_SCHEMA["description"],
        emoji="guard",
    )
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
