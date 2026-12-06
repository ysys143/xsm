# Vendored dag-manager

xsm uses this copy of jstack's `dag-manager` when jstack's own is not enabled for the calling
session (`xsm wbs status`, `xsm wbs check`: `xsm/wbs_status.py`). jstack's copy is preferred when it
is enabled.

- **Source:** https://github.com/ysys143/jstack, `skills/public/workflow/dag-manager/`
- **Tag:** `v0.0.8`
- **Tag commit:** `5dbfcf8af847a39fb15c062cc815d3de6bcaf610` (2026-12-03T17:20:35+09:00)
- **Release date:** 2026-12-03 (GitHub release v0.0.8)
- **License:** MIT, "Copyright (c) 2026 Jaesol Shin" (`LICENSE` here; the same text as jstack's `LICENSE` at the tag)
- **Modified:** no. Every file below is the byte-for-byte content of that path at the tag
  (`git show v0.0.8:skills/public/workflow/dag-manager/<file>`), and was checked identical to the
  copy jstack 0.0.8 installs under `payload/skills/dag-manager/`.

`tests/test_wbs_bundled.py` checks the files against these hashes. Do not edit a vendored file
here: refresh the whole copy instead.

| File | sha256 |
|---|---|
| `SKILL.md` | `9776dc7fb75f179c44d71cb45566208c96454793d8279f468448187b7c55d8a2` |
| `NOTICE` | `be24fe5bdecf69011da0ed367156624aa9f2c01292a8931dc68fda3547cfc8e5` |
| `scripts/wbs.py` | `ddcf4fe577f7e3cc2fbf7ba576ccaac07e7c8bfa9368fbee52b8ef7306d2e1f5` |
| `scripts/render_views.py` | `7f1f1bf5e7fb59a953e0b647ec26a924db1be4cc54c8b3a2cf81396093709532` |
| `scripts/test_wbs.py` | `4a5dbecf941bd0e714378f52ce64aed8882fdfbb7026db705acbe5915ab6bfe3` |
| `references/schema-and-cli.md` | `27578046124631e3ec9f989efb7dc1c4b704ba9b1da7b9e8a272940d9975b54a` |
| `references/cases-and-limits.md` | `cffcdfd91fef3be31b0793e666395cf4bb6f1eb3e60ceb5048ad95ca29dc236c` |
| `guide/README.md` | `3eb0da24b2e0a0b1af522e6cd593cef99352d78f749eb34efeea06527b468cc5` |
| `guide/WBS.md` | `f2e014981c028a188f3e843b8411b0db1470e513a604296cfb5881faee9b74f8` |
| `guide/wbs.json` | `ca3422b0b8770d1e7c46d0397cf6ce447dc4a4a94c947b0ce778832a46da90af` |
| `LICENSE` | `e1519da0914777ee648e1863c86d181ed05614a3676a4b5b7ec0ad1bef4b7eea` |

## Refreshing

1. Take the latest jstack release (tag and commit) and copy the same ten files from
   `skills/public/workflow/dag-manager/` at that tag into this folder, unmodified, together with the
   release's `LICENSE`.
2. Recompute the sha256 of every file (`shasum -a 256`) and update the table above, the tag, the commit
   id and the release date; set `VERSION` in `xsm/wbs_status.py` (BUNDLED_VERSION) to the new tag.
3. Run `python3 -m unittest tests.test_wbs_bundled tests.test_wbs_status tests.test_wbs_check`, with
   `python3` and `/usr/bin/python3` (3.9).

This folder is not a Python package (no `__init__.py`), is not under `skills/` (so Claude and Codex do not
load its `SKILL.md` as a skill of the xsm plugin), and is only run as a command: `python3
xsm/vendor/dag-manager/scripts/wbs.py ...`.
