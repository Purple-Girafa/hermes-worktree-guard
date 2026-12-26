# Troubleshooting

Every message the plugin can produce, what causes it, and what to do. The
hook's block messages all start with `git-worktree-guard: `; the tool's
refusals arrive as JSON text with `ok: false` and an `error` string.

## Hook block messages

### `could not check the write target; use a dedicated linked worktree.`

Checking the path failed unexpectedly (for example an unreadable directory).
The guard blocks rather than letting the write through. Check the path and its
permissions.

### `cannot establish a write target; use a dedicated linked worktree.`

The write target path was missing, empty, not a string, or could not be
resolved (for example an embedded null byte). The hook fails closed and
blocks the write.

Note: on Python 3.13 and newer a symlink loop does not raise during path
resolution, so it does not produce this message. The loop stays in the
resolved path, and a write target that sits inside a primary checkout is then
refused with the `refused write_file in primary Git checkout` message
below, so the write is still blocked.

Fix: pass a well-formed, absolute path in the tool arguments.

### `refused write_file in primary Git checkout at <path>. Create a dedicated linked worktree before editing.`

The write target resolves inside the main checkout of a repository. This is
the normal protection doing its job.

Fix: call `git_worktree_start` and write inside the returned worktree path.
Do not disable the hook to get around it; that is what it exists for.

### `refused patch in unregistered Git worktree at <path>. Create a dedicated linked worktree before editing.`

The target sits in a checkout whose `.git` is a file that does not point at a
registered worktree directory (a copied or half-moved tree).

Fix: re-create the tree with `git worktree add`, or start a fresh worktree
with `git_worktree_start`.

## Tool errors (`git_worktree_start`)

### `arguments must be an object`

The registered handler received something other than a mapping. Fix: call the
tool with a JSON object such as `{"repo": "/srv/checkout"}`.

### `repo must be a path`

`repo` was missing, empty, not a string, or could not be resolved to an
absolute path. Fix: pass the absolute path of a checkout root.

### `name must be a string`

`name` was present but not a string. Fix: omit it, or pass a string.

### `invalid control character in argument`

`repo` or `name` contained a control character (code point below 32, or
127). Fix: remove hidden characters, often introduced by copy and paste.

### `repo must be a primary Git checkout root`

The path is not a primary checkout root: it is a subdirectory, a linked
worktree, or a directory whose `.git` is a file. Fix: pass the root of the
main checkout.

### `origin URL not found in repository config`

`<repo>/.git/config` has no `url` under the section `remote "origin"`, or
`.git` is a file rather than a directory. Fix: add the remote with
`git remote add origin <url>` and check the path points at the checkout root.

### `git fetch origin --prune failed`

Git could not reach or authenticate against `origin`. The handler strips Git
stderr from the returned JSON, so check the fetch yourself from the checkout:
run `git fetch origin --prune` there and read the error. Common causes: no
network access to the remote, expired credentials, or a wrong remote URL.

### `no origin default branch found after fetch`

None of `origin/HEAD`, `origin/main`, `origin/master` resolved after the
fetch. Fix: run `git remote set-head origin --auto` in the checkout, or make
sure the remote has a `main` or `master` branch.

### `worktree path already exists`

`<repo>/.worktrees/<name>` already exists. Fix: pick another `name`, or clean
up the old tree with `git worktree remove <path>` (then `git worktree prune`).

### `git worktree add failed`

Git refused to create the worktree. The most common cause is that the branch
`hermes/<name>` already exists from an earlier run with the same name. Fix:
choose a different name, or delete the stale branch with
`git branch -D hermes/<name>` after checking it holds nothing you need.

### `created worktree failed clean-base verification`

After creation, the worktree's `HEAD` did not match the resolved base SHA, or
its status was not clean. Something else wrote to the tree while it was being
created (a background process, a filesystem sync, or a concurrent agent).
Fix: remove the tree with `git worktree remove --force <path>` and try
again. Repeated failures suggest another process is active in
`<repo>/.worktrees/`.

### `worktree bootstrap failed`

An unexpected operating-system, runtime, or configuration error happened
during the call. The details are deliberately not returned, because Git
stderr can contain a remote URL or credential-helper output. Fix: reproduce
the steps manually (`git fetch origin --prune`, then `git worktree add`) from
the checkout root and read the real error there.

## Test suite problems

- **`git` not found.** Install Git; the tests create real repositories in
  temporary directories.
- **Path mismatches on systems with symlinked temporary roots.** The suite
  resolves temporary paths before comparing them, so this should not happen;
  if it does, report it with the exact assertion output.
- **The `.hypothesis/` directory appears in the repository root.** That is
  the property-test cache. It gitignores itself; you can delete it at any
  time.
- **`ModuleNotFoundError: hypothesis` or `ruff`.** Install the development
  requirements: `python -m pip install -r requirements-dev.txt`.

## Getting more detail

The plugin intentionally returns little information. To debug a refusal, run
the same Git commands by hand from the checkout root:

```bash
git fetch origin --prune
git rev-parse --verify origin/HEAD || git rev-parse --verify origin/main
git worktree list
```

The reading material for the behaviour behind every message above is in
[configuration.md](configuration.md).
