# ENGINE-001 hotfix — 2.0.0-alpha.4.1

Direct HTTPS references on explicitly configured hosts may include exactly two public conversion parameters: out=epub or cbz and md5 (32 hexadecimal characters). The original query is preserved in the HTTP request. Other parameters, duplicates, credentials, fragments, redirects, private addresses and non-HTTPS URLs remain forbidden. Pending jobs cannot contain a query. This is not a source-specific integration. Use only files authorized for download/export. Schema unchanged (4). Real remote converter behavior is not covered by mocked tests.
