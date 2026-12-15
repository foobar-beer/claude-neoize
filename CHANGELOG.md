# Changelog

## 0.17.0

- Resolve the product by walking up to the nearest `.neoize`, so `wf` works from any subdirectory of a multi-repo workspace.
- A review-kind criterion is satisfied by a passing cross-model review directly, with no hand-attached evidence.
- The dashboard shows an awaiting-owner state and records review and screenshot evidence kinds.
- The done gate re-checks the merge result, so two independently green branches cannot leave `main` red.
