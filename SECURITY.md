# Security policy

## Supported version

Security fixes apply to the maintained main branch and the latest explicitly approved release. The isolated validation candidate is not a published release.

## Private reporting

Prefer GitHub private vulnerability reporting when available. Otherwise contact the repository maintainer privately. Do not place credentials, private keys, exploit details, customer data or user data in public issues. Include affected component, version, impact and minimum reproduction information.

## Release trust

The Companion is extract-only portable software; there is no custom installer. The official CPython Windows x64 input and exact wheel hashes are pinned. Preserve observation-only, TLS, credential, and addon messaging boundaries. Require dependency review at moderate severity or higher and exact-lock vulnerability checks. Fail closed on missing mandatory checks or incomplete evidence.

Every main pull request must run the required validation, source and package tests, independent Windows reproducibility comparison and release identity checks. Source and CurseForge packages must match the canonical tracked source. Product component inventory and runtime BOM are separate and must be version-consistent. No tag, attestation, draft release or publication is authorized by a green validation alone. Those actions require explicit approval, exact commit and version, and readback.

CI and deterministic packages do not prove live WoW/Warcraft Logs or installation acceptance.
