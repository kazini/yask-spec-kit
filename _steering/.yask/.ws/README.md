---
kind: steering
description: "This project's tool settings and stored data. Generated in _steering/.ws/ from the shipped copy the first time ws runs; the tool itself lives in _steering/.yask/_toolstore/."
---
# .ws
Template for the project's `_steering/.ws/`: `ws` copies these files in when missing. The project's copies are in force and are never replaced by an update; new release options reach them only through `update.reconcile` in `_steering/.yask/yask.yaml` (additive only). Generated in the project's copy, ignored by git through `_steering/.gitignore`, created when first needed: `snapshots/`, `cache/`, `reports/`, `backups/` (verified bundles written before archive and purge). `update-notes.md` records what the last update changed in your files.

- `config.yaml`: modules enabled, budgets, thresholds, task and git settings, naming, other workspace defaults.
- `check.yaml`: exceptions to `ws check`, by finding code and path.
- `folders.yaml`: what `map`, `find` and `check` do with each folder (`ws folders`).
- `retention.yaml`: lifecycle per kind of raw material.
- `redaction.yaml`: patterns applied before saving or committing.

How the files fit together: `ws` reads every `*.yaml` here, and the shipped ones in `_steering/.yask/.ws/` beneath them, as one configuration. A project value wins whichever file holds it; a key the project does not set falls back to the shipped default. Maps merge key by key; a list replaces the shipped list whole (so `modules.enabled` can drop a default), except lists of maps with a declared identity (`conventions.ids.alternatives`, by `pattern`), which fuse entry by entry. `config.yaml` has authority: a key another file also sets keeps the `config.yaml` value and `ws check` warns, naming both files and lines. The same key set differently in two other files is a warning, or an error for `conventions.*`, `folders.*`, `secrets.*` and `modules.enabled`. You can add a YAML file of your own, for one block such as `conventions:`; keys `ws` does not know are kept and ignored. A file that does not parse is an error in `ws check` and its keys are skipped; `config.yaml` itself must parse.
