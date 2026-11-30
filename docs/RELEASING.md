# Releasing FolderPack

Status: **not yet publicly released.** The repo is in publishable shape
for manual git installs. Remaining work per channel:

## Already in place

- Standalone node pack layout (root `__init__.py` + `WEB_DIRECTORY`).
- `pyproject.toml` with `[project]` name/version and `[tool.comfy]`
  `PublisherId` / `DisplayName` ("FolderPack"), `requires-comfyui`.
- MIT `LICENSE`, README with install + wiring, no third-party dependencies
  beyond ComfyUI core.
- Tests runnable without ComfyUI: `python3 -m pytest tests -q`.

## Comfy Registry (registry.comfy.org, the Manager "node packs" channel)

1. **Public GitHub repo.** The Registry publishes from GitHub; this Forgejo
   repo is private. Create a public GitHub mirror (or move canonical
   hosting) and point `[project.urls] Repository` at it.
2. **Claim the publisher id.** Sign in at registry.comfy.org and claim the
   PublisherId used in `pyproject.toml` (currently `chris` — change it if
   taken), then mint a Registry API/access token.
3. **Publish a version.** Bump `version` in `pyproject.toml` per release
   (published versions are immutable), then either run
   `comfy node publish` (comfy-cli) with the token, or use the Comfy
   Registry GitHub Action (`Comfy-Org/publish-node-action`) with the token
   as a repo secret. Git-tag releases to match (`v0.1.0`, ...).
4. **Icon and screenshots** (optional but expected): add `Icon` to
   `[tool.comfy]` and screenshots in the README. An example workflow now
   lives in `example_workflows/`; a minimal core-only example alongside
   the heavy showcase would still help first-time users.
5. Expect a security/governance pass: these nodes read a user-chosen
   folder and write output + a `.folder-queue.json` ledger. That is the
   feature; be ready to explain it in the listing.

## ComfyUI-Manager legacy list (optional)

Submit the GitHub repo to `ltdrdata/ComfyUI-Manager`
(`custom-node-list.json`) via PR. New installs increasingly use the
Registry instead.

## Never change

Node class names (`FolderQueueSaveImage`, etc.), display names, input
names, or the ledger filename/format without a migration — saved user
workflows and in-progress folder queues depend on them.
