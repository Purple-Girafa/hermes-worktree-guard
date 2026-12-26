<p align="center"><img src="assets/logo.png" alt="Purple Girafa logo" width="100"></p>

<h1 align="center">Hermes Worktree Guard</h1>

<p align="center"><b>Clean linked Git worktrees per task with fail-closed primary-checkout protection</b></p>

<p align="center">One worktree per task. Primary checkout stays clean. No external dependencies.</p>

<p align="center">
<img src="https://img.shields.io/badge/version-2.0.7-8a2be2" alt="version 2.0.7">
<img src="https://img.shields.io/badge/python-3.10%2B-6a0dad" alt="Python 3.10 or newer">
<img src="https://img.shields.io/badge/license-Apache--2.0-4b0891" alt="license Apache-2.0">
</p>

> [!IMPORTANT]
> <sub>Hermes Agent plugin. Runs locally against your own Git repositories with your existing Git setup; no external server or Purple Girafa account is needed.</sub>

Hermes plugin for one clean linked worktree per session or task, with direct
writes to primary checkouts refused.

## What it is

Hermes Worktree Guard gives an agent a safe, repeatable way to start working on a
Git repository without touching the main checkout:

- `git_worktree_start` fetches `origin`, resolves the exact SHA of the remote
  default branch, creates a named branch and a linked worktree under
  `.worktrees/`, and verifies that the new worktree sits exactly on that SHA
  with a clean working tree.
- A `pre_tool_call` hook refuses `write_file` and `patch` when their target
  resolves inside a primary Git checkout or an unregistered Git worktree.
  Linked worktrees and paths outside Git remain writable.
- `terminal` and `execute_code` run normally. The plugin adds no sandbox of
  its own.

The plugin is plain Python on top of the Hermes plugin API and the `git`
command, with no third-party runtime dependencies.

## Who it is for

Anyone running Hermes agents that make repeated or parallel changes to Git
repositories. Each task gets its own worktree, the primary checkout stays
clean, and an agent cannot accidentally edit the wrong tree. It also works
as a reference example of a fail-closed Hermes hook.

## Purple Girafa login and workspace

None are needed. The plugin works against Git repositories on your own
machine. It needs no Purple Girafa account, no login key, and no workspace
access, and it connects to no Purple Girafa service. The only network
activity is the `git fetch origin` you would run yourself, using the Git
credentials already configured on your machine.

## Install

The manifest name is `git-worktree-guard`. Install disabled first, then enable
it as a separate step after you have checked it:

```bash
RELEASE_SHA=$(git ls-remote https://github.com/Purple-Girafa/hermes-worktree-guard.git \
  "refs/tags/v2.0.7" | cut -f1)
hermes plugins install https://github.com/Purple-Girafa/hermes-worktree-guard.git \
  --ref "$RELEASE_SHA" --no-enable --yes-deps
```

Verified against Hermes Agent v1.1.1. `--ref` pins the install to one immutable
40-character Git commit SHA (supported on Hermes v1.1.1 and newer);
`--yes-deps` keeps the install non-interactive. Inspect it with
`hermes plugins show git-worktree-guard`.

Enable it as a separate step
(`hermes plugins enable git-worktree-guard --allow-tool-override`;
the flag makes the enable non-interactive). Installing from a local git
checkout works through an explicit `file://` URL (a bare local path is
rewritten to a github.com URL and fails):
`hermes plugins install "file:///path/to/hermes-worktree-guard" --ref "$RELEASE_SHA" --no-enable --yes-deps`.

Keep rollback copies outside every plugin discovery root (see below).

## Configure

The plugin reads no environment variables and no configuration file, and it
needs no keys. Its only inputs are the two tool parameters:

| Parameter | Required | Meaning |
| --- | --- | --- |
| `repo` | yes | Path to the root of a primary Git checkout. |
| `name` | no | Task name used for the worktree directory and branch name. |

The tool returns JSON text. On success it contains `path`, `branch`,
`base_ref`, and `base_sha`. On refusal it contains `ok: false` plus an
`error` string. Everything the code fixes or reads, including timeouts, name
sanitisation, the branch prefix, and how Git error output is redacted, is
documented in [docs/configuration.md](docs/configuration.md). Every message
the plugin can produce is explained in
[docs/troubleshooting.md](docs/troubleshooting.md).

## Use

Call the tool with the checkout root and a task name:

```text
git_worktree_start(repo="/srv/checkout", name="task-42")
```

The result looks like this (`<name>` is the sanitised task name):

```json
{
  "ok": true,
  "path": "/srv/checkout/.worktrees/<name>",
  "branch": "hermes/<name>",
  "base_ref": "origin/main",
  "base_sha": "<full commit SHA>"
}
```

After that, point the agent at the returned `path`. Writes inside the new
worktree go through; writes back into `/srv/checkout` itself are refused with
a message that starts with `git-worktree-guard: `. When the task is merged,
remove the worktree with `git worktree remove` (or `git worktree prune` after
manual cleanup).

## Working Rules

1. One session uses one linked worktree. Remove it and run `git worktree prune` after merge.
2. Reviewers use their own worktree or read-only Git object inspection; they do not enter the author's worktree.
3. Every change uses a branch and merge/pull request; never push directly to `main`.
4. Require CI checks to be green before calling a change ready.
5. Before push, verify `git diff --name-status origin/main...HEAD` contains only intended files.
6. Every fix adds a regression test that fails before the fix.
7. Self-runtime plugins, hooks, and sandboxes should be reviewed before installation and kept reversible.

## Deployment layout and rollback

Stage rollback trees outside every plugin discovery root (for example in the
profile's `plugin-backups/` next to `plugins/`), never as timestamped
siblings of the installed plugin. Hermes scans plugin directories by manifest
key, not by directory name, so a sibling backup copy can shadow the intended
release even in a new session.

The registered `git_worktree_start` handler accepts a Hermes
argument object and returns JSON text on success or refusal. To verify an
upgrade, invoke the registered tool from a fresh session on a disposable
HTTPS-origin checkout; a direct Python helper call is not equivalent.

## Security notes

- The plugin inherits your normal Git configuration and credential helper.
  It never reads, stores, or returns credentials, and it never embeds them in
  repository URLs.
- Git subprocesses run with `GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=Never`,
  `GIT_EDITOR=true`, and `GIT_PAGER=cat`, with standard input closed, so Git
  never waits for interactive input. Timeouts are bounded: 3 seconds for the
  checkout-classification lookups, 10 seconds for base-ref resolution and
  post-creation verification, and 120 seconds for fetch and worktree
  creation.
- The registered tool strips Git stderr from every result it returns, because
  stderr can contain a remote URL or credential-helper output.
- The hook fails closed: when it cannot establish a write target, it blocks
  the write instead of allowing it.
- The plugin does not push, merge, or delete branches. Its only effect on a
  repository is creating worktrees under `.worktrees/` and their branches.

## Run the tests

The suite needs Git and two Python packages listed in
[requirements-dev.txt](requirements-dev.txt) (hypothesis for property-based
tests, ruff for linting):

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m unittest discover -v -s tests
```

## License

Apache-2.0. See [LICENSE](LICENSE).

Copyright 2026 Purple Girafa. See [NOTICE](NOTICE).
