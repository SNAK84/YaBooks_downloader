# BOOKORBIT-002 — 2.0.0-alpha.28

Manual local export of completed, authorized audiobooks. EPUB staging and the machine API remain unchanged. Set the separate audio export directory in Settings → Storage; empty disables it. As of alpha.28.1 all storage roles use the same mounted roots, including /bookorbit-drop and subdirectories. The directory must be writable by UID/GID 568 and separate from working files and results. EPUB and audiobook export roots may coincide or be nested. Additional directory mounts outside protected system/service roots are discovered from Linux mountinfo. Example additional Compose mount (replace host path with your actual audio library):

    - "/actual/host/audiobooks:/storage/bookorbit-audio"

Select /storage/bookorbit-audio in YaBooks and configure BookOrbit to scan that same library with Folder as Book. No BookOrbit API key required for filesystem handoff. Do not mount a broad system directory. Verify real import and library grouping with one authorized audiobook first.

Author / optional Series / optional Number. Title / numbered M4A or MP3 chapters and cover.jpg; M4B is copied as 01.m4b with its existing embedded metadata and chapters. The internal metadata.json is not exported (audio tags retained). ZIP members must be stored, flat, regular, unencrypted, numbered consecutively and bounded by source size; unsafe, duplicate or incomplete entries fail. Unknown author/title have fallback names; path components are sanitized. No re-encoding or deletion of original.

Hidden staging directory and Linux renameat2(RENAME_NOREPLACE) publish the complete book atomically without overwriting even an empty existing directory; unsupported filesystem fails closed. BookOrbit must ignore hidden staging directories. Same-job ledger prevents repeat export after handoff; name conflicts fail rather than merge different editions. A crash after publication and before SQLite commit can require manual reconciliation; no automatic deletion of already-published files. Hard crash before publication may leave hidden staging. Trusted POSIX mount and no concurrent external modifications to parent directories are required. No confirmed BookOrbit scan, automatic export, rescan or targetBookId attachment. Existing SQLite schema retained; old settings get an empty audio export field. CI uses synthetic fixtures; real NAS integration not verified.


## alpha.28.2 — general-purpose manual export

The UI uses generic export labels. EPUB is copied byte-for-byte into a temporary file and published via renameat2(RENAME_NOREPLACE), never hardlinked. Manual EPUB and audio layouts are independent settings (flat, author_book, author_series_book); flat audio keeps one folder per book. Structured EPUB uses the book folder and title filename. The external integration EPUB API retains the legacy flat UUID filename. The existing per-job export ledger is unchanged, so previously exported jobs are not copied again simply by changing settings. No source deletion or overwriting. Real NAS validation remains required.

## alpha.28.3 — export templates

Separate Export settings group. Manual export accepts bounded relative templates with author, series, number, title and book tokens. The final component contains title or book; EPUB adds .epub and audio uses the last component as book directory. Empty standalone token components are omitted; names sanitized. Server previews the same renderer with synthetic metadata, including missing series/author. Legacy layout applies when no custom template is stored. Machine EPUB API remains flat. No source deletion, overwrite or automatic repeat export.

## alpha.28.4 — explicit manual repeat

A historical ledger entry is returned by default, even if an importer consumed the file. The manual UI offers a second explicit confirmation and POST /api/v1/exports/{id}?repeat=true. This uses current paths/templates and updates the latest handoff only after successful no-overwrite publication. Existing destination files are not changed; failure preserves the previous ledger. Machine integration endpoint remains idempotent and has no repeat option.
