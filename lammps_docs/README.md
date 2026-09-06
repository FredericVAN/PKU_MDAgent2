# Offline LAMMPS documentation

This directory contains versioned, read-only documentation snapshots for
agentic rollouts. The harness discovers a completed `<version>/html` snapshot
when `LAMMPS_DOCS_DIR` is unset. An explicit `LAMMPS_DOCS_DIR` always wins.

`22Jul2025-update4` was generated from the official LAMMPS Git tag
`stable_22Jul2025_update4`, commit
`611ca3b7f8525ba802373b04f9e3d632d515f7e3`. Its `manifest.json` records the
source, generator version, per-file SHA-256 hashes, aggregate hash, and Pandoc
conversion warnings. The HTML is rollout input; it is not fetched or rebuilt
during training.

To build another pinned snapshot from an official LAMMPS source checkout:

```bash
python -m lammps_agent_core.build_documentation_snapshot \
  --source-doc-dir /path/to/lammps/doc \
  --output lammps_docs/<version> \
  --version '<LAMMPS version>' \
  --source-ref '<official git tag>' \
  --source-commit '<full commit SHA>' \
  --pandoc /path/to/pandoc
```

The builder refuses to overwrite a non-empty output directory.
