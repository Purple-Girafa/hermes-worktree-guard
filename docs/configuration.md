# Configuration reference

Hermes Worktree Guard has no environment variables, no settings file, and no
keys. This page documents everything the code reads, everything it fixes, and
the exact shapes it returns, so you can rely on the behaviour without reading
the source.

## Tool: `git_worktree_start`

### Parameters

| Parameter | Type | Required | Meaning |
| --- | --- | --- | --- |
| `repo` | string | yes | Path to the root of a primary Git checkout. Relative paths are resolved against the current working directory; `~` is expanded. |
| `name` | string | no | Task name. It is sanitised and used for the worktree directory and the branch name. An empty name gets a random one. |

### What the tool does, in order

1. Resolves `repo` to an absolute path with symlinks resolved.
2. Walks up from the path to the nearest directory containing `.git`, then
   compares `git rev-parse --git-dir` with `git rev-parse --git-common-dir`.
   The path must be the root of a primary (non-linked) checkout; anything
   else is refused.
3. Reads `<repo>/.git/config` with Python's `configparser` (raw, no
   interpolation) and requires a `url` under the section `remote "origin"`.
   The value is only checked for presence; it is never fetched, rewritten, or
   returned.
4. Runs `git fetch origin --prune`.
5. Resolves the base commit: the first of `origin/HEAD`, `origin/main`,
   `origin/master` that `git rev-parse --verify` accepts.
6. Sanitises `name` (see below) and computes the target
   `<repo>/.worktrees/<clean_name>` and the branch `hermes/<clean_name>`. If
   the target directory already exists, the call is refused.
7. Runs `git -c checkout.workers=8 -c checkout.thresholdForParallelism=100
   worktree add <target> -b hermes/<clean_name> <base_sha>`.
8. Verifies the result: `git rev-parse HEAD` in the new worktree must equal
   `base_sha`, and `git status --porcelain --untracked-files=all` must be
   empty. Otherwise the call reports a verification failure.

### Name sanitisation

- Every character outside `[A-Za-z0-9._-]` becomes `-`.
- Leading and trailing `-`, `.`, and `_` are stripped.
- The result is truncated to 40 characters.
- If nothing remains, the name becomes `task-` followed by 8 random hex
  characters.

### Fixed values

| Setting | Value |
| --- | --- |
| Worktree root | `.worktrees/` under the checkout root |
| Branch prefix | `hermes/` |
| Base-ref candidates | `origin/HEAD`, `origin/main`, `origin/master` (first that resolves wins) |
| Checkout parallelism | `checkout.workers=8`, `checkout.thresholdForParallelism=100` |
| Name truncation | 40 characters after sanitisation |
| Empty-name fallback | `task-<8 hex characters>` |

### Timeouts and subprocess environment

All Git calls run as `git -C <repo> ...` with output captured and standard
input closed. The subprocess environment is a copy of the plugin's own
environment with these additions:

| Variable | Value | Why |
| --- | --- | --- |
| `GIT_TERMINAL_PROMPT` | `0` | Git must never prompt for credentials on a terminal. |
| `GCM_INTERACTIVE` | `Never` | The Git credential manager must not open interactive windows. |
| `GIT_EDITOR` | `true` | No editor can be invoked. |
| `GIT_PAGER` | `cat` | No pager can be invoked. |

Everything else, including `HOME`, `PATH`, and your `GIT_CONFIG*` settings,
is inherited, so your normal credential helper and `~/.gitconfig` apply.

Timeouts: 3 seconds for the checkout-classification lookups, 10 seconds for
base-ref resolution and for the post-creation verification calls, and 120
seconds for `git fetch` and `git worktree add`.

### Results

Success:

```json
{
  "ok": true,
  "path": "<absolute worktree path>",
  "branch": "hermes/<clean_name>",
  "base_ref": "origin/main",
  "base_sha": "<full commit SHA>"
}
```

Refusal: `{"ok": false, "error": "<message>"}`, sometimes with `"path"` added
when an existing path is involved. Two failure paths also carry a `"detail"`
key holding the last 1000 characters of Git stderr; the registered handler
strips that key before returning, because stderr can contain a remote URL or
credential-helper output. See [troubleshooting.md](troubleshooting.md) for
the message list.

### Registered handler behaviour

The handler registered in Hermes takes a mapping and returns JSON text. It
rejects, before running any Git command:

- arguments that are not an object;
- a missing, empty, or non-string `repo`;
- a non-string `name`;
- control characters (code points below 32, or 127) in `repo` or `name`.

If the underlying call raises an `OSError`, `ValueError`, `RuntimeError`,
subprocess error, or `configparser` error, the handler returns
`{"ok": false, "error": "worktree bootstrap failed"}` instead of propagating
the exception.

## Hook: `pre_tool_call`

The hook inspects every tool call and does the following:

1. It only acts on `write_file` and `patch` with object arguments. Every
   other tool call passes through untouched.
2. It resolves `args["path"]` (same resolution rules as the tool: expand
   `~`, make absolute, resolve symlinks). If the path cannot be resolved, the
   call is blocked. The hook fails closed.
3. It classifies the resolved target by walking up to the nearest `.git`:
   - No `.git` anywhere up the tree: the path is outside Git; the write is
     allowed.
   - `--git-dir` differs from `--git-common-dir`: the target is inside a
     linked worktree; the write is allowed.
   - Same directory, and `.git` is a file: the target is an unregistered Git
     worktree; the write is blocked.
   - Same directory, and `.git` is a directory: the target is the primary Git
     checkout; the write is blocked.
4. Block results carry `action: "block"` and a message that starts with
   `git-worktree-guard: `.

The hook reads no configuration. There is deliberately no setting to weaken
it: if you want a path writable, put it in a linked worktree.

## What the plugin reads from the system

- `<repo>/.git/config`, only to check that `remote "origin"` has a `url`.
- The repository state, through `git` subcommands only.
- Nothing else. No files, no network endpoints, no accounts.
