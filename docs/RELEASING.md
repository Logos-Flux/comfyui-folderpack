# Releasing FolderPack

Forgejo (`agents/comfyui-folderpack`) is the working repo. Public releases
are mirrored to GitHub under Logos Flux:
<https://github.com/Logos-Flux/comfyui-folderpack>. The Registry identity
is node id `folderpack`, publisher `logos-flux`; both are immutable once
published, so do not change them casually.

## Already in place

- Standalone node pack layout (root `__init__.py` + `WEB_DIRECTORY`).
- `pyproject.toml` with node id `folderpack`, semantic version,
  `PublisherId = "logos-flux"`, `DisplayName = "FolderPack"`, icon,
  GitHub repository URLs, and `requires-comfyui = ">=0.44.0"`.
- MIT `LICENSE` held by Logos Flux, README with install + wiring, no
  third-party dependencies beyond ComfyUI core.
- Minimal and showcase example workflows in `example_workflows/`.
- `.comfyignore` excluding `docs/` and `tests/` from the Registry archive.
- GitHub Actions for tests and for publishing to the Comfy Registry
  (`.github/workflows/`, the publish action needs the
  `REGISTRY_ACCESS_TOKEN` secret on the GitHub repo).
- Tests runnable without ComfyUI: `python3 -m pytest tests -q`.

## Cutting a release

1. Land work on Forgejo `main` through the usual PR flow and run the tests.
2. Bump `version` in `pyproject.toml` (semver; published versions are
   immutable) and merge that bump.
3. Push `main` and a matching `vX.Y.Z` tag to the GitHub remote, then cut
   the GitHub release from the tag with brief notes.
4. Publish to the Comfy Registry from the GitHub copy: the publish action
   runs when `pyproject.toml` changes on `main` (or trigger it manually),
   or run `comfy node publish` locally with the publisher API key. The key
   lives in OpenBao at `secret/agents/claude-code/comfy-registry-logos-flux`
   and as the GitHub repo secret `REGISTRY_ACCESS_TOKEN`. Never commit it.
5. Verify the new version on registry.comfy.org and by installing it into
   a clean ComfyUI custom_nodes folder.

## Remaining before the first Registry publish

- Claim publisher `logos-flux` while signed in at registry.comfy.org,
  mint its API key, store it in OpenBao (path above) and as the GitHub
  repo secret.
- Optional screenshots in the README/listing.
- Expect a security/governance pass: these nodes read a user-chosen folder
  and write output + a `.folder-queue.json` ledger. That is the feature;
  be ready to explain it in the listing.

## Never change

Node class names (`FolderQueueSaveImage`, etc.), display names, input
names, or the ledger filename/format without a migration — saved user
workflows and in-progress folder queues depend on them.
