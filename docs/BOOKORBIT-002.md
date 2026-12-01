# BOOKORBIT-002 — 2.0.0-alpha.28

Manual local export of completed, authorized audiobooks. EPUB staging and the machine API remain unchanged. Set the separate audio export directory in Settings → Storage; empty disables it. As of alpha.28.1 all storage roles use the same mounted roots, including /bookorbit-drop and subdirectories. The directory must be writable by UID/GID 568 and separate from working files and results. EPUB and audiobook export roots may coincide or be nested. Additional directory mounts outside protected system/service roots are discovered from Linux mountinfo. Example additional Compose mount (replace host path with your actual audio library):

    - "/actual/host/audiobooks:/storage/bookorbit-audio"

Select /storage/bookorbit-audio in YaBooks and configure BookOrbit to scan that same library with Folder as Book. No BookOrbit API key required for filesystem handoff. Do not mount a broad system directory. Verify real import and library grouping with one authorized audiobook first.

Author / optional Series / optional Number. Title / numbered M4A or MP3 chapters and cover.jpg; M4B is copied as 01.m4b with its existing embedded metadata and chapters. The internal metadata.json is not exported (audio tags retained). ZIP members must be stored, flat, regular, unencrypted, numbered consecutively and bounded by source size; unsafe, duplicate or incomplete entries fail. Unknown author/title have fallback names; path components are sanitized. No re-encoding or deletion of original.

Hidden staging directory and Linux renameat2(RENAME_NOREPLACE) publish the complete book atomically without overwriting even an empty existing directory; unsupported filesystem fails closed. BookOrbit must ignore hidden staging directories. Same-job ledger prevents repeat export after handoff; name conflicts fail rather than merge different editions. A crash after publication and before SQLite commit can require manual reconciliation; no automatic deletion of already-published files. Hard crash before publication may leave hidden staging. Trusted POSIX mount and no concurrent external modifications to parent directories are required. No confirmed BookOrbit scan, automatic export, rescan or targetBookId attachment. Existing SQLite schema retained; old settings get an empty audio export field. CI uses synthetic fixtures; real NAS integration not verified.

