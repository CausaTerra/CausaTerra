# 1. Provenance files hold portable paths only

Status: approved by the maintainer (2026-12-16); design review pending.

## Context

Run manifests, replication reports and extract provenance files are meant to be published with a deposit. They currently
hold absolute paths, which include the user's account name, and they verify only from the original machine.

## Options

1. Write portable paths into the one manifest and the one provenance file.
2. Keep full paths and write a second, cleaned copy for deposit.

## Decision

Option 1. Paths inside the study folder are relative, paths inside the data home start with `$CAUSATERRA_HOME`, and any
other absolute path is reduced to `<external>/<file name>`, with its SHA-256 kept.

## Consequences

- There is no private variant to upload by mistake.
- An external input cannot be located from the manifest; `verify` says it was not checked.
- Saved formats change (`schema_version` `1.1`); `1.0` files are still read the old way.
- Every new field that can hold a path must pass through the same function; a scan of all output files tests this.
