# BRAND-003 — standalone staging

Generate a new local tree from committed tracked blobs, not from a working directory containing local changes or secrets:

```bash
python3 scripts/prepare_bookfetch.py /tmp/BookFetch-candidate
```

The output must not already exist and must be outside the old checkout. It contains no .git history or CLI sources. SOURCE-MANIFEST.json records the source commit and SHA-256 for each file. No push or repository creation is performed. New namespace ghcr.io/nyxorlabs/bookfetch, service/container bookfetch, main workflow, new README/ignore rules and migration guide. Retain all internal persistence/API names and UID/GID 568:3000. Existing updater in v2 is unchanged. Generated updater accepts existing legacy recovery journal image references while requiring new targets in the BookFetch repository.

The candidate CI is tested locally in the existing fork without publishing candidate artifacts, using a local Git index, isolated regressions, Compose validation and shell syntax. New GHCR publication requires manually dispatched main workflow with publish=true in NyxorLabs/BookFetch. It is not enabled by default. This is technical staging only, not a legal clearance. The repository must be created by the owner (connector lacks create-repository); keep private until rights/provenance and provider permissions are reviewed. Do not copy upstream history. No live NAS migration performed.
