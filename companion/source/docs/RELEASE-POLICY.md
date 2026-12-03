# Release policy

The candidate validation pipeline is artifact-only and is not an authorization to publish. Preserve the required validate check. All main PRs must exercise dependency review (moderate or higher), current-lock vulnerability audit, source and runtime tests, source release packaging and independent Windows build comparison. A failed, cancelled or skipped mandatory job blocks validate.

For each version, use canonical VERSION, both TOCs and Python metadata. A tag must be exactly v plus VERSION. Require exact source commit, source ZIP, CurseForge Bridge ZIP, portable Windows ZIP, complete ZIP, checksums, product component SBOM, runtime SBOM and release/audit documents. Source ZIP retains canonical repository layout so existing build and test entrypoints work without duplicating the addon.

A release operator may stage a draft only after separately approved exact commit/version, verified artifact bytes, approved license scope, provenance attestations and current main CI. Check for existing release/tag conflicts. No automatic tag creation or publishing. Review existing and proposed assets, read back draft assets and verify hashes. Publish only after separate approval. Signed GitHub attestations and actual draft staging remain separate privileged execution steps, not simulated success.

Full third-party native subcomponent inventory (for example libraries embedded in wheels/CPython) requires additional provider/build evidence if demanded. The product component inventory covers declared first-party and third-party packages; it must not be called exhaustive native composition. Preserve original license notices. No repository-wide open-source grant is inferred.

Rollback: keep the prior exact source tree and hashes, remove only an independently approved new draft if necessary, and never replace unrelated releases or protection. No live WoW/WCL or junction/reparse-point acceptance is inferred from CI.
