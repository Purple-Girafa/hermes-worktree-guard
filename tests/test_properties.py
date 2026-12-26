"""Property-based tests for the guard's real logic.

The plugin itself has no runtime dependencies; these tests only need
hypothesis (see requirements-dev.txt). They exercise the functions in the
plugin's ``__init__.py``: path resolution, the pre-tool-call write matcher,
``.git/config`` parsing, checkout-root detection, worktree name handling
through ``git_worktree_start``, and the registered handler's argument
validation and stderr redaction.
"""

from __future__ import annotations

import configparser
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hypothesis import HealthCheck, given, settings, strategies as st


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "__init__.py"

# The health-check name for differing shrunken executions was renamed across
# hypothesis releases; accept either spelling.
_EXTRA_SUPPRESSED = tuple(
    check
    for check in (getattr(HealthCheck, name, None) for name in ("differing_executors", "differing_executions"))
    if check is not None
)

# Git-touching properties: fewer, slower examples, no deadline pressure.
GIT_SETTINGS = settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, *_EXTRA_SUPPRESSED],
)
FAST_SETTINGS = settings(
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)

BLOCK_PREFIX = "git-worktree-guard: "


def load_guard():
    spec = importlib.util.spec_from_file_location("git_worktree_guard", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_git(path: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


class ResolvePathProperties(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = load_guard()

    @given(st.one_of(st.text(), st.none(), st.integers(), st.binary(), st.lists(st.text())))
    @FAST_SETTINGS
    def test_resolve_path_is_none_or_absolute_for_any_input(self, value):
        result = self.guard._resolve_path(value)
        self.assertTrue(result is None or isinstance(result, Path))
        if result is not None:
            self.assertTrue(result.is_absolute())

    @given(
        st.text(min_size=1).filter(
            lambda s: bool(s.strip())
            and ".." not in s
            and s != "."
            and not s.startswith(("/", "~"))
            and not any(ord(c) < 32 or ord(c) == 127 for c in s)
        )
    )
    @FAST_SETTINGS
    def test_resolve_path_of_relative_text_stays_under_the_base(self, value):
        base = Path("/srv/checkout")
        result = self.guard._resolve_path(value, base=base)
        self.assertIsNotNone(result)
        self.assertTrue(result.is_absolute())
        # Plain relative text must not escape above the base.
        self.assertIn(base, result.parents or ())

    @given(st.integers(min_value=0, max_value=31), st.text(max_size=6), st.text(max_size=6))
    @FAST_SETTINGS
    def test_resolve_path_never_raises_on_control_characters(self, code, head, tail):
        value = head + chr(code) + tail
        try:
            result = self.guard._resolve_path(value)
        except Exception as exc:  # noqa: BLE001 - the property is "never raises"
            self.fail(f"_resolve_path raised {type(exc).__name__} on {value!r}: {exc}")
        self.assertTrue(result is None or result.is_absolute())


class PreToolCallHookProperties(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = load_guard()
        self.tempdir = TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.cwd = Path(self.tempdir.name).resolve()
        cwd_patcher = patch("pathlib.Path.cwd", return_value=self.cwd)
        cwd_patcher.start()
        self.addCleanup(cwd_patcher.stop)

    @given(
        st.sampled_from(["write_file", "patch", "terminal", "execute_code", "read_file", ""]),
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(),
            st.text(),
            st.lists(st.text()),
            st.dictionaries(
                st.text(),
                st.one_of(st.none(), st.text(), st.integers(), st.lists(st.text())),
            ),
        ),
    )
    @FAST_SETTINGS
    def test_hook_only_blocks_write_tools_and_never_raises(self, tool_name, args):
        result = self.guard._on_pre_tool_call(tool_name=tool_name, args=args)
        if not isinstance(args, dict) or tool_name not in self.guard.DIRECT_WRITE_TOOLS:
            self.assertIsNone(result)
            return
        self.assertTrue(
            result is None
            or (
                isinstance(result, dict)
                and result.get("action") == "block"
                and isinstance(result.get("message"), str)
                and result["message"].startswith(BLOCK_PREFIX)
            ),
            f"unexpected hook result for {tool_name} {args!r}: {result!r}",
        )

    @given(
        st.one_of(st.none(), st.text(), st.integers(), st.lists(st.text())),
    )
    @FAST_SETTINGS
    def test_hook_blocks_write_tools_without_a_usable_path(self, path_value):
        if isinstance(path_value, str) and path_value.strip():
            # Only truly unusable values must block; usable ones may pass.
            return
        result = self.guard._on_pre_tool_call(
            tool_name="write_file",
            args={"path": path_value} if path_value is not None else {},
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["action"], "block")
        self.assertTrue(result["message"].startswith(BLOCK_PREFIX))


class OriginUrlProperties(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = load_guard()

    @given(st.text())
    @FAST_SETTINGS
    def test_origin_url_returns_value_or_configparser_error(self, content):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git_dir = repo / ".git"
            git_dir.mkdir()
            (git_dir / "config").write_text(content, encoding="utf-8")
            try:
                value = self.guard._origin_url(repo)
            except configparser.Error:
                # Malformed configs must surface as configparser errors only;
                # the registered handler turns those into a refusal.
                return
            self.assertTrue(value is None or isinstance(value, str))

    @given(
        st.text(
            alphabet=st.characters(blacklist_categories=("Cs", "Cc")),
            min_size=1,
            max_size=40,
        )
    )
    @FAST_SETTINGS
    def test_origin_url_reads_the_remote_origin_url_verbatim(self, url):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            git_dir = repo / ".git"
            git_dir.mkdir()
            (git_dir / "config").write_text(
                '[remote "origin"]\n\turl = %s\n' % url, encoding="utf-8"
            )
            value = self.guard._origin_url(repo)
            self.assertEqual(value, url.strip())


class GitRootProperties(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = load_guard()

    @given(st.integers(min_value=1, max_value=5))
    @FAST_SETTINGS
    def test_git_root_walks_up_to_the_checkout(self, depth):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "checkout"
            (root / ".git").mkdir(parents=True)
            leaf = root
            for level in range(depth):
                leaf = leaf / f"level{level}"
                leaf.mkdir()
            self.assertEqual(self.guard._git_root(leaf), root)
            leaf_file = leaf / "file.txt"
            leaf_file.write_text("content\n", encoding="utf-8")
            self.assertEqual(self.guard._git_root(leaf_file), root)

    @given(st.integers(min_value=1, max_value=3))
    @FAST_SETTINGS
    def test_git_root_is_none_without_a_git_directory(self, depth):
        with TemporaryDirectory() as tmp:
            leaf = Path(tmp).resolve()
            for level in range(depth):
                leaf = leaf / f"plain{level}"
                leaf.mkdir()
            self.assertIsNone(self.guard._git_root(leaf))


class StartHandlerProperties(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = load_guard()

    @given(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(),
            st.floats(allow_nan=False),
            st.text(),
            st.lists(st.text()),
            st.dictionaries(
                st.text(),
                st.one_of(st.none(), st.text(), st.integers(), st.lists(st.text())),
            ),
        )
    )
    @FAST_SETTINGS
    def test_handler_returns_json_dict_without_stderr_detail(self, args):
        with TemporaryDirectory() as tmp:
            cwd_patcher = patch("pathlib.Path.cwd", return_value=Path(tmp).resolve())
            cwd_patcher.start()
            try:
                raw = self.guard._start_handler(args)
            finally:
                cwd_patcher.stop()
        self.assertIsInstance(raw, str)
        payload = json.loads(raw)
        self.assertIsInstance(payload, dict)
        self.assertIn("ok", payload)
        # Git stderr (which can carry remote URLs or credential-helper output)
        # must never travel back through the registered handler.
        self.assertNotIn("detail", payload)

    @given(st.one_of(st.integers(min_value=0, max_value=31), st.just(127)), st.text(max_size=4))
    @FAST_SETTINGS
    def test_handler_rejects_control_characters_before_any_git_call(self, code, tail):
        # A visible first character keeps the value past the handler's
        # "repo must be a path" emptiness check so the control-character
        # check is the one exercised here.
        bad = "x" + chr(code) + tail
        with patch.object(self.guard, "_run_git") as run_git:
            raw = self.guard._start_handler({"repo": bad})
            payload = json.loads(raw)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"], "invalid control character in argument")
            run_git.assert_not_called()
            raw = self.guard._start_handler({"repo": "/definitely/not/a/checkout", "name": bad})
            payload = json.loads(raw)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"], "invalid control character in argument")
            run_git.assert_not_called()


class WorktreeStartProperties(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = load_guard()

    def _repo_with_origin(self, tmp: Path) -> Path:
        repo = tmp / "repo"
        repo.mkdir()
        run_git(repo, "init", "-b", "main")
        run_git(repo, "config", "user.email", "***")
        run_git(repo, "config", "user.name", "Property Test")
        (repo / "tracked.txt").write_text("baseline\n", encoding="utf-8")
        run_git(repo, "add", "tracked.txt")
        run_git(repo, "commit", "-m", "baseline")
        remote = tmp / "origin.git"
        run_git(tmp, "init", "--bare", str(remote))
        run_git(repo, "remote", "add", "origin", str(remote))
        run_git(repo, "push", "-u", "origin", "main")
        run_git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
        return repo

    @given(st.text())
    @GIT_SETTINGS
    def test_worktree_start_creates_a_clean_linked_tree_for_any_name(self, name):
        with TemporaryDirectory() as tmp:
            repo = self._repo_with_origin(Path(tmp).resolve())
            result = self.guard.git_worktree_start(str(repo), name)
            if not result["ok"]:
                self.assertIn(
                    result["error"],
                    {
                        "git fetch origin --prune failed",
                        "no origin default branch found after fetch",
                        "git worktree add failed",
                        "worktree path already exists",
                        "created worktree failed clean-base verification",
                    },
                )
                return
            worktree = Path(result["path"])
            clean = worktree.name
            self.assertRegex(clean, r"^[A-Za-z0-9._-]+$")
            self.assertTrue(clean)
            self.assertLessEqual(len(clean), 40)
            self.assertEqual(result["branch"], "hermes/" + clean)
            self.assertEqual(result["base_sha"], run_git(repo, "rev-parse", "origin/main").strip())
            self.assertEqual(run_git(worktree, "rev-parse", "HEAD").strip(), result["base_sha"])
            self.assertEqual(run_git(worktree, "status", "--porcelain", "--untracked-files=all").strip(), "")
            # The created tree is a registered linked worktree: writable, and
            # the primary checkout stays blocked for direct writes.
            self.assertTrue((worktree / ".git").is_file())
            self.assertIsNone(self.guard._classify_path(worktree))
            self.assertEqual(self.guard._classify_path(repo), "primary Git checkout")
            self.assertIsNone(
                self.guard._on_pre_tool_call(
                    tool_name="write_file", args={"path": str(worktree / "new.py")}
                )
            )
            refusal = self.guard._on_pre_tool_call(
                tool_name="write_file", args={"path": str(repo / "new.py")}
            )
            self.assertIsNotNone(refusal)
            self.assertEqual(refusal["action"], "block")
            self.assertIn("primary Git checkout", refusal["message"])

    @given(st.text(min_size=1))
    @GIT_SETTINGS
    def test_worktree_start_refuses_paths_that_are_not_primary_checkouts(self, name):
        with TemporaryDirectory() as tmp:
            repo = self._repo_with_origin(Path(tmp).resolve())
            nested = repo / "docs" / "deep"
            nested.mkdir(parents=True)
            result = self.guard.git_worktree_start(str(nested), name)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "repo must be a primary Git checkout root")


if __name__ == "__main__":
    unittest.main()
