# BRAND-002 — server separation and migration preparation (alpha.34.2)

## Evidence

Baseline: SNAK84/YaBooks_downloader v2 commit fb34fba9dc371d247f63f244322b7207c19da719, successful CI run 46652553347. Upstream Rennats/YaBooks_downloader main observed at 5ac1f259ab51a9d536e96046902aaa9253547480. The fork, upstream and older kettle017/RU_Bookmate_downloader repository have no repository-wide license indicated in repository metadata. The upstream tree has no server/ directory. Exact Git blob matches across the inspected upstream and current trees are limited to .gitignore, requirements.txt and historical src files: __init__.py, books.py, comics.py, config.py and utils.py. None are in the server candidate allowlist.

Preliminary source comparison: server/yandex.py, yandex_oauth.py, prepare_epub.py, prepare_audio.py, prepare_cbz.py and engine.py against upstream src/audiobooks.py, books.py, comics.py, auth.py, downloader.py and YaBooks_downloader.py. A simple contiguous-line comparison (trim whitespace, skip blank and full-line comments) returned no matching runs of three or more lines starting with a line at least 12 characters long. No static src import or /legacy/src reference found in those six server files. This is limited evidence only: no semantic clone detection, complete history/provenance review or legal certification. A broader automated comparison was not completed within available connector limits. Historical REFACTOR-002 explicitly notes source inspection, not clean-room development.

## Isolated candidate

scripts/check_server_boundary.py builds a temporary candidate tree from a narrow list of tracked files, rejects nonregular tracked entries and static imports of inherited CLI modules, runs all server and updater regression tests without the old CLI in the candidate directory, and removes the temporary tree. CI performs this check before the existing Compose and Docker smoke checks. No independent distribution archive is created or published by this script. Current deployment remains on the original fork and existing GHCR name.

Candidate includes server Python/SVG assets and MIT search notice, Dockerfile, server dependency files, deployment YAML, updater and its helpers, server/updater tests and existing workflow. Historical CLI, src/, requirements.txt, CLI tests, historical README, inherited .gitignore, working data and secrets are excluded. New standalone documentation, ignore rules, release workflow and package namespace must be prepared after clearance; the current workflow deliberately still targets v2 and the existing image.

## Independent publication gate

Preserve attribution to Rennats, kettle017 and stepan163s, and keep the MIT notice for the search contribution. No general license is declared for inherited code. Confirm redistribution permissions or establish independently authored portions and clear remaining provenance before a standalone public release. Provider access/export authorization is a separate unresolved requirement. A new repository must not receive the old fork history or historical CLI by default. The destination NyxorLabs/BookFetch is planned, not created. Repository creation is not supported by the available GitHub connector, so the owner will need to create the destination in GitHub once the publication approach is agreed. No changes to the existing main branch, data, image repository or container naming during this phase.

## Migration acceptance

After clearance and a new destination build: verify license notices, test image provenance and container health, preserve the old stopped deployment and exact mount sources/destinations, backup all persistent state, and only then migrate to TrueNAS Apps. Maintain 568:3000 and port 8788; retain internal SQLite, API, cookie and token paths. Do not start simultaneous instances. Review dependency vulnerabilities and complete live NAS acceptance before RC.

Follow-up: [BRAND-003](BRAND-003.md) prepares and validates a local candidate; no new repository has been populated.
