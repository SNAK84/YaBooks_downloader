# REFACTOR-002 — alpha.25

Runtime separation, not a clean-room or legal certification.

- Prior runtime depended on CLI imports in server/yandex.py, the local /legacy mount, and CLI availability in configured().
- New server HTTP client uses the existing v2 metadata interface and previously observed resource paths. It does not import, mount or package src/. Bounded JSON, fixed API host, TLS, no redirects and no proxy environment. The existing entitlement/export checks, archive validation and processing remain.
- Existing CLI files and Git history remain in this fork. No new NyxorLabs repository or license is declared. Source inspection was used; this is not clean-room development. No public supported export API or redistribution permission has been established.
- The existing offline audio reference convention and OAuth fallback client identity are unchanged; verify rights, authorization and service terms before independent distribution. Audit source-level similarity across all modules, dependencies and historical provenance before choosing a license. Do not copy upstream history into a new independent project without rights.
- Synthetic tests cover transport, metadata, denied access, redirects and all three resource routes. Real authorized downloads, metadata parity and clean image installation require NAS acceptance. No DB migration.
