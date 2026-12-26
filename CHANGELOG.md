# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [2.0.7] - 2026-12-26

- README: replaced the stale Hermes v0.19.0 install wording with verified Hermes Agent v1.1.1 instructions: `--ref "$RELEASE_SHA"` pins the install to one immutable 40-character commit SHA, `--yes-deps` keeps installs non-interactive, and `file://` URLs work for local git checkouts. Version-pin bump only; no code changes.

## [2.0.6] - 2026-12-26

### Fixed
- README: replaced the invalid `--ref` install flag with the verified Hermes v0.19.0 install command; documented `--allow-tool-override` for non-interactive enable and local-path install for version pinning.

## [2.0.5] - 2026-12-26

### Changed
- Normalized the public GitHub repository name to `Purple-Girafa/hermes-worktree-guard`, updated the README title, install URL, `NOTICE`, and version metadata.

## [2.0.4] - 2026-12-26

### Fixed
- Replace paraphrased `LICENSE` text with the verbatim OSI Apache License 2.0 text.

## [2.0.3] - 2026-12-26

### Added

- Purple Girafa logo (`assets/logo.png`) and root `NOTICE` file.

### Changed

- Standardized the README header, badges, and license footer to match the Purple Girafa GitHub layout.

## [2.0.2] - 2026-12-22

### Added

- Property-based tests for path resolution, the pre-write hook, origin URL
  parsing, checkout classification, argument validation and worktree creation.
- `docs/configuration.md` and `docs/troubleshooting.md`.

### Changed

- Relicensed under Apache-2.0.

### Fixed

- Write targets that cannot be resolved, such as paths with an embedded null
  byte, now fail closed with a clear message instead of raising. A
  `RuntimeError` from path resolution (a symlink loop raises one on Python
  versions older than 3.13) is treated as "unresolvable" too, so the guard
  fails closed on every supported Python version.
- On Python 3.13 and newer a symlink loop does not raise during resolution.
  The loop stays in the resolved path, and the hook still blocks a write
  inside a primary checkout by classifying the path instead.
- Tests resolve temporary paths before comparing them, so they pass on
  systems where the temporary root sits behind a symlink.

### Earlier

- 2026-11-29: adopted the repository documentation baseline (CHANGELOG,
  decision records, MR template).
