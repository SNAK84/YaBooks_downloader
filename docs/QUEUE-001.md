# QUEUE-001 — 2.0.0-alpha.3

Persistent authenticated queue with add, list, details, pause, resume, cancel, status filters and pagination. Duplicate active jobs with the same normalized HTTPS reference and format are rejected. Source references are stored as text only; the server does not fetch them. No query strings or credentials. No download worker, actual transfer, progress or BookOrbit integration yet.

## Upgrade
Pull v2 and image; stop the container; back up /mnt/NVME/YaBooks/data/yabooks.sqlite3 to a new file; start with YABOOKS_BIND_IP=192.168.13.10. Schema 2 migrates to schema 3, preserving admin and sessions. No password reset required. For rollback, stop and restore the alpha.2 backup before using the older image. Test only within trusted LAN or HTTPS with Secure cookies. Existing CLI and main are unchanged.
