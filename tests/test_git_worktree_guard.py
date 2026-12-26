from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "__init__.py"


def load_guard():
    spec = importlib.util.spec_from_file_location("git_worktree_guard", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git(path: Path, *args: str, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return completed.stdout


def blocked(result: object) -> bool:
    return isinstance(result, dict) and result.get("action") == "block"


class GitWorktreeGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = TemporaryDirectory()
        self.tmp = Path(self.tempdir.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.email", "guard-test@example.com")
        git(self.repo, "config", "user.name", "Guard Test")
        (self.repo / "tracked.txt").write_text("baseline\n", encoding="utf-8")
        git(self.repo, "add", "tracked.txt")
        git(self.repo, "commit", "-m", "baseline")
        self.guard = load_guard()

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def add_origin(self) -> Path:
        remote = self.tmp / "origin.git"
        git(self.tmp, "init", "--bare", str(remote))
        git(self.repo, "remote", "add", "origin", str(remote))
        git(self.repo, "push", "-u", "origin", "main")
        git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
        return remote

    def add_linked_worktree(self) -> Path:
        linked = self.repo / ".worktrees" / "task"
        git(self.repo, "worktree", "add", "-b", "task", str(linked), "HEAD")
        return linked

    def test_blocks_direct_write_in_primary_checkout(self) -> None:
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(self.repo / "new.py"), "content": "x = 1\n"},
        )
        self.assertTrue(blocked(result))
        self.assertIn("primary Git checkout", result["message"])

    def test_blocks_relative_direct_write_from_primary_checkout(self) -> None:
        with patch("pathlib.Path.cwd", return_value=self.repo):
            result = self.guard._on_pre_tool_call(
                tool_name="patch",
                args={"path": "tracked.txt", "old_string": "baseline", "new_string": "changed"},
            )
        self.assertTrue(blocked(result))

    def test_allows_direct_write_in_registered_linked_worktree(self) -> None:
        linked = self.add_linked_worktree()
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(linked / "new.py"), "content": "x = 1\n"},
        )
        self.assertIsNone(result)

    def test_allows_terminal_without_modification(self) -> None:
        result = self.guard._on_pre_tool_call(
            tool_name="terminal",
            args={"command": "git status --short", "workdir": str(self.repo)},
        )
        self.assertIsNone(result)

    def test_allows_execute_code_without_modification(self) -> None:
        result = self.guard._on_pre_tool_call(
            tool_name="execute_code",
            args={"code": 'print("normal")'},
        )
        self.assertIsNone(result)

    def test_blocks_direct_write_through_symlink(self) -> None:
        alias = self.tmp / "repo-alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(alias / "new.py"), "content": "x = 1\n"},
        )
        self.assertTrue(blocked(result))

    def test_worktree_tool_fetches_remote_and_creates_clean_linked_tree(self) -> None:
        self.add_origin()
        result = self.guard.git_worktree_start(str(self.repo), "issue-57")
        self.assertTrue(result["ok"], result)
        worktree = Path(result["path"])
        self.assertTrue(worktree.is_dir())
        self.assertEqual(result["base_sha"], git(worktree, "rev-parse", "HEAD").strip())
        self.assertEqual("", git(worktree, "status", "--porcelain", "--untracked-files=all").strip())

    def registered_start(self):
        from unittest.mock import Mock
        ctx = Mock()
        self.guard.register(ctx)
        entry = ctx.register_tool.call_args.kwargs
        self.assertEqual(entry["name"], "git_worktree_start")
        return entry["handler"]

    def test_registered_start_accepts_argument_mapping_and_returns_json(self) -> None:
        import json
        self.add_origin()
        handler = self.registered_start()
        task_name = "dispatched"
        raw = handler({"repo": str(self.repo), "name": task_name})
        self.assertIsInstance(raw, str)
        result = json.loads(raw)
        self.assertTrue(result["ok"], result)
        worktree = Path(result["path"])
        # Compare resolved paths: temporary roots can sit behind a symlink
        # (for example /var -> /private/var on macOS) and the tool resolves.
        self.assertEqual(worktree, (self.repo / ".worktrees" / task_name).resolve())
        self.assertEqual(git(worktree, "branch", "--show-current").strip(), f"hermes/{task_name}")
        self.assertEqual(git(worktree, "rev-parse", "HEAD").strip(), git(self.repo, "rev-parse", "origin/main").strip())
        self.assertEqual(git(worktree, "status", "--porcelain"), "")

    def test_registered_start_returns_json_error_without_origin(self) -> None:
        import json
        raw = self.registered_start()({"repo": str(self.repo)})
        self.assertIsInstance(raw, str)
        self.assertIn("origin", json.loads(raw)["error"])
        self.assertFalse((self.repo / ".worktrees").exists())

    def test_registered_start_rejects_invalid_arguments_before_git(self) -> None:
        import json
        handler = self.registered_start()
        for args in (None, {}, {"repo": 4}, {"repo": "bad\x00path"},
                     {"repo": str(self.repo), "name": 5}, {"repo": str(self.repo), "name": "bad\nname"}):
            with self.subTest(args=args), patch.object(self.guard, "_run_git") as run_git:
                raw = handler(args)
                self.assertIsInstance(raw, str)
                result = json.loads(raw)
                self.assertFalse(result["ok"])
                self.assertTrue(result["error"])
                run_git.assert_not_called()

    def test_registered_start_does_not_return_remote_stderr(self) -> None:
        import json
        self.add_origin()
        with patch.object(self.guard, "_run_git", return_value=subprocess.CompletedProcess([], 1, "", "private-remote-diagnostic")):
            raw = self.registered_start()({"repo": str(self.repo)})
        self.assertIsInstance(raw, str)
        self.assertNotIn("private-remote-diagnostic", raw)
        self.assertIn("fetch", json.loads(raw)["error"])

    def test_worktree_tool_inherits_normal_git_credential_helper(self) -> None:
        self.add_origin()
        home = self.tmp / "home"
        home.mkdir()
        gitconfig = home / ".gitconfig"
        gitconfig.write_text("[credential]\n\thelper = store\n", encoding="utf-8")
        observed: list[dict[str, str]] = []
        real_run = subprocess.run
        target_repo_arg = str(self.repo.resolve())

        def capture_run(*args, **kwargs):
            if args and isinstance(args[0], list) and args[0][:3] == ["git", "-C", target_repo_arg]:
                observed.append(dict(kwargs.get("env") or {}))
            return real_run(*args, **kwargs)

        with patch.dict(os.environ, {"HOME": str(home)}, clear=False), patch(
            "git_worktree_guard.subprocess.run", side_effect=capture_run
        ):
            result = self.guard.git_worktree_start(str(self.repo), "credential-test")

        self.assertTrue(result["ok"], result)
        seen_target_repo = False
        for env in observed:
            if env.get("HOME") == str(home):
                seen_target_repo = True
                self.assertNotEqual("/dev/null", env.get("GIT_CONFIG_GLOBAL"))
                self.assertNotIn("GIT_CONFIG_NOSYSTEM", env)
                self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertTrue(seen_target_repo)

    def test_worktree_tool_refuses_repo_without_origin(self) -> None:
        result = self.guard.git_worktree_start(str(self.repo), "issue-57")
        self.assertFalse(result["ok"])
        self.assertIn("origin", result["error"])

    def test_blocks_unregistered_gitdir_file(self) -> None:
        fake = self.tmp / "fake-worktree"
        fake.mkdir()
        (fake / ".git").write_text("gitdir: /does/not/exist\n", encoding="utf-8")
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(fake / "new.py"), "content": "x = 1\n"},
        )
        self.assertTrue(blocked(result))
        self.assertIn("unregistered Git worktree", result["message"])

    def test_allows_paths_outside_git_checkouts(self) -> None:
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(self.tmp / "notes.txt"), "content": "safe\n"},
        )
        self.assertIsNone(result)

    def test_blocks_write_target_with_embedded_null_byte(self) -> None:
        # Regression: Path.resolve() raises ValueError on embedded null bytes;
        # the hook must fail closed with a block instead of raising.
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": str(self.repo) + "\x00new.py", "content": "x = 1\n"},
        )
        self.assertTrue(blocked(result))
        self.assertIn("cannot establish a write target", result["message"])

    def test_worktree_tool_refuses_repo_path_with_null_byte(self) -> None:
        result = self.guard.git_worktree_start(str(self.repo) + "\x00bad")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "repo must be a path")

    def test_blocks_unknown_user_home_target(self) -> None:
        # Regression: expanduser() raises RuntimeError for an unknown user.
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": "~no-such-user-for-guard-test/x", "content": ""},
        )
        self.assertTrue(blocked(result))
        self.assertIn("cannot establish a write target", result["message"])

    def test_blocks_symlink_loop_target(self) -> None:
        # Regression: before Python 3.13 resolve() raises RuntimeError on a loop.
        loop = self.repo / "loop"
        loop.symlink_to(loop)
        result = self.guard._on_pre_tool_call(
            tool_name="write_file", args={"path": str(loop / "x.py"), "content": ""}
        )
        self.assertTrue(blocked(result))

    def test_resolve_runtime_error_fails_closed_on_any_python(self) -> None:
        # Version-independent regression: a symlink loop raises RuntimeError
        # from Path.resolve() only on some Python versions and platforms, so
        # patch resolve() itself instead of building a loop. Any resolve
        # failure must be treated as "unresolvable" and fail closed on every
        # supported Python.
        with patch.object(Path, "resolve", side_effect=RuntimeError("symlink loop")):
            start = self.guard.git_worktree_start(str(self.repo))
            result = self.guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(self.repo / "x.py"), "content": ""}
            )
        self.assertFalse(start["ok"])
        self.assertEqual(start["error"], "repo must be a path")
        self.assertTrue(blocked(result))
        self.assertIn("cannot establish a write target", result["message"])

    def test_blocks_when_classification_raises(self) -> None:
        def explode(path: Path) -> None:
            raise RuntimeError("unexpected")

        original = self.guard._classify_path
        self.guard._classify_path = explode
        try:
            result = self.guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(self.repo / "x.py"), "content": ""}
            )
        finally:
            self.guard._classify_path = original
        self.assertTrue(blocked(result))


if __name__ == "__main__":
    unittest.main()
