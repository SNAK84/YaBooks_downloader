# BRAND-001 — Nyxor BookFetch (alpha.34)

Approved display name: Nyxor BookFetch; short: BookFetch; publisher: NyxorLabs; tagline: Find. Download. Deliver.

## Compatibility phase

The server display branding is independent of persistent technical identifiers. Retain existing v2 repository and branch, Compose service yabooks, container yabooks-downloader, GHCR repository ghcr.io/snak84/yabooks-downloader, port 8788, YABOOKS_* settings, SQLite schema 14, yabooks_session cookie, browser theme storage, data/work/cache filenames and API paths. This update changes the display brand, original static SVG favicon, login/header/callback titles, /api/v1/info name and OCI image metadata only. The API name is a display string; integration routes and protocol unchanged. No move or deletion of existing installation, no change to main/CLI 1.0. Existing updater remains compatible. Real UI acceptance pending.

## Planned destination (not created)

NyxorLabs/BookFetch; ghcr.io/nyxorlabs/bookfetch; container and directory bookfetch; port 8788. Separate repository/package creation, migration, final public deployment YAML, and update compatibility will be handled in a later step. Preserve actual bind mounts, existing user accounts, token files, jobs, downloaded results and permissions (568:3000). Do not start two apps using one data directory.

## Provenance and licensing gate

The existing GitHub fork is SNAK84/YaBooks_downloader; upstream Rennats/YaBooks_downloader (itself based on kettle017/RU_Bookmate_downloader). No repository-wide license was found in the fork or upstream metadata. The existing server/LICENSE-yandex-book-api.txt covers the attributed third-party search code only, not the whole project. Keep attribution and notices. No new license is asserted for inherited code. Before standalone public redistribution under the new account, obtain suitable authorization or separate and verify independently authored code and its dependencies. GitHub's right to view and fork a public repository does not by itself establish general redistribution or relicensing rights. See https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository. Do not copy the historical CLI tree into a new standalone repository as a shortcut. Provider authorization is a separate issue (AUTH-003).

## Approved visual direction (alpha.34.1)
The operator selected the stacked-book B mark with magnifier, bookmark and speed lines. The design has been manually reconstructed as editable SVG paths from the approved raster reference; typography is a system sans-serif approximation, not an exact pixel trace. The square 512×512 SVG is server/bookfetch.svg; horizontal lockups are server/bookfetch-logo-light.svg and server/bookfetch-logo-dark.svg. All are self-contained vector assets, no embedded bitmap or external font. The login and shared header use the mark and a responsive HTML wordmark. Violet accents and navy-tinted neutral surfaces are used in both themes. Contrast regression tests check key foreground/background pairs. No data migration, repository transfer or container rename. Actual browser/TrueNAS UI acceptance remains pending.

Next phase: [BRAND-002](BRAND-002.md), an isolated server candidate check and documented provenance limitations. No standalone publication yet.
