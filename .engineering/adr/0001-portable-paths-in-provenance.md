# 1. Provenance files hold portable paths only

Status: direction chosen by the maintainer (2026-12-16); revised after design reviews 1 to 3.

## Context

Run manifests, replication reports and extract provenance files are meant to be published with a deposit. They currently
hold absolute paths, which include the user's account name, and they verify only from the original machine. A published
manifest is also read on someone else's machine, so it must not be trusted to say what may be read or written there.

## Options

1. Write portable paths into the one manifest and the one provenance file.
2. Keep full paths and write a second, cleaned copy for deposit.

## Decision

Option 1. Paths inside the study folder are relative, paths inside the data home start with `$CAUSATERRA_HOME`, and any
other absolute path is reduced to `<external>/<file name>`, with its SHA-256 kept. Listed path fields are rewritten by
meaning, and every written JSON is then swept for the study folder, data home and home directory.

When reading a `1.1` manifest, the folders that config and inputs may be read from come from the person verifying, not
from the manifest alone; tables and artifacts are read from the manifest's own folder. A panel that cannot be located is
named by the verifier and accepted on a matching hash. No computed hash is printed and no network path is followed.

## Consequences

- There is no private variant to upload by mistake.
- An external input cannot be located from the manifest; `verify` says it was not checked unless the panel is named with
  `--panel`.
- Saved formats change (`schema_version` `1.1`, `study_inputs` becomes a list); `1.0` manifests still resolve inputs the
  old way, apart from network paths (on Windows, any path starting with a separator) and dot files.
- A new path field must be added to the list to be rewritten well; the sweep and a scan of all output files catch a miss.
