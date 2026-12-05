# Handoff

## Projects in play

- **`../cityzero`** (`/Users/steve/Documents/Files/code/cityzero`) — main project: Mapillary image download → COLMAP reconstruction → Gaussian Splatting. `README.md` is the research log. Development paused May 22, 2026 (IP-overlap note).
- **`../cityzero-cli`** (`/Users/steve/Documents/Files/code/cityzero-cli`) — newer, canonical spin-off of the downloader CLI (pip package `cityzero` v0.2.2, own git history). Supersedes `cityzero/mapillary/`.

## Where the data lives

- **Azure** (`az` CLI, logged in): storage account `cityzerobackup`, RG `cityzero`, share `cityzeroshare` → 807.7 GiB total.
  - `images/` 575,451 JPGs, 161.8 GiB
  - `images_tar/images.tar` 162.2 GiB (duplicate of images/)
  - `ft_match_db/database.db` 421.4 GiB (largest item)
  - `mapper_db/database.db` 43.8 GiB
  - `mapper_tar/` 10.9 GiB, `snapshots/`, `image_boxes/`, `coordinates/`, `colmap_db_schemas/`
- Image counts are consistent everywhere: 575,753 found / 575,450 downloaded (metadata in `cityzero/data/sf_geodata/` and Azure). The 3.68M figure in the log is discovered coordinates, not downloaded images.
- **Backblaze** `b2:cityzero-sf-backup` is referenced in docs but the rclone key no longer resolves (restricted to a vanished bucket). Azure is the live archive.

## Encryption / sealed log

- `cityzero/blobs/YYYY-MM-DD/{entry,code}.age`, encrypted with `age`, committed by a GitHub Action in the private log repo.
- Public SHA-256 hashes for each entry are in `cityzero/README.md` (~line 544).
- Verify: `age -d -i PRIVATE_KEY blobs/DATE/entry.age | shasum -a 256`.
- Private key is not on this machine (no identity in `~/.config/age` or the repo).

## Recent cleanup (this session, uncommitted)

Moved CS156 coursework out of `cityzero/` to `~/Documents/Files/minerva/Academics/fall-2026/CS156/`; deleted `tmp/`, `.google-doc-exports-test/`, root `__pycache__/`, `.DS_Store`s, and the stale `cityzero/mapillary/` copy (its `scripts/get_gps_coords.py` was preserved to `wip/scripts/`). `git status` shows the deletions.

## Open threads

- Duplicate image storage in Azure (loose files + tar, ~162 GiB) and Hot tier → possible prune/tiering.
- `cityzero/pyproject.toml` still describes only the Mapillary downloader (v0.1.0) while the real pipeline lives under `wip/`.
- `zerosearch/` itself is empty apart from this file.

## Compute tooling installed (Dec 5, 2026)

### Modal

- **CLI**: installed with `uv tool install modal` → `modal` 1.7.0 at `~/.local/bin/modal`.
- **Python library**: `uv pip install --python ~/.venvs/global/bin/python3 modal` → 1.7.0 importable from the global venv (also ended up in `cityzero/.venv`).
- **Auth**: an existing profile (`stiven-martinez`) already works; `modal app list` authenticated successfully. `modal setup` is interactive (browser) and was not needed.

### Chalk

- **CLI**: v1.59.0 at `~/.chalk/bin/chalk`, installed with the official `curl -s -L https://api.chalk.ai/install.sh | sh`; the installer added `~/.chalk/bin` to `PATH` in `~/.zshrc`.
- **SDK**: `chalkcompute` 2.15.2 in the global venv (`uv pip install`).
- **Auth**: logged in as stiven.martinez@uni.minerva.edu, team `zerosearch` (`zrsrvtacydnwnrpj`). `chalk login` was done interactively by Steve.
- **Target**: environment `dev` (`zrsr370067c9`), matching the sandboxes dashboard URL; project id in that URL is `cmxaxl4nr2agq011j0oe77f1g` but is not confirmed locally because there is no `chalk.yaml` in `cityzero` (`chalk init` was not run).
- **Smoke test**: hello-world sandbox `cfa05caf-9866-4d0a-8f16-a90ebd2d001f` ran `python -c 'print("Hello from the sandbox!")'` (exit 0), then was terminated and verified `terminated` via `Sandbox.list_all()`. Script: `/tmp/chalk-hello/sandbox.py`.
- **MCP**: no Chalk MCP tools exist in the Pi session; `chalk mcp configure-claude` / `configure-codex` were skipped as they only configure Claude Code / Codex.
