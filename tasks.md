---
kind: working
description: "Open tasks. Open items only; finished tasks are deleted and their outcome recorded elsewhere."
cadence: every-session
---
# Tasks
One line per task: `- [t-<4 hex>] <text>`. Nothing but the id goes inside `[ID]`. A label goes after the bracket only when it carries information: `for=@name` for a specific addressee, a state while relevant, a timestamp when the moment matters. When labels are used, tools read them by name and `for=` goes after any timestamp by default. Relations go on an indented line below: `requires=[t-<4 hex>], required_by=[t-<4 hex>], intersects=[t-<4 hex>]; touching=<path-or-folder[,; ...]>`. Optional: `due=YYYY-MM-DD pri=xlo|lo|mid|hi|xhi|1..5 ext=xlo|lo|mid|hi|xhi|1..5 sev=xlo|lo|mid|hi|xhi|1..5 ms=m-<4 hex>`.
- `for=@name` is who it is addressed to, written after the bracket, not inside `[ID]`; omit it when nobody is assigned. Add `by=@name` only when who proposed it matters. The container follows the value, not the key: `[...]` wraps an id list and `<...>` wraps content labels (paths, sections, quoted phrases). Any relation key may take either — `touching=[...]` is an id list and `requires=<...>` is a content-label list — so choose the form that matches what is written. `touching=<...>` optionally names the paths a task is scoped to edit: paths, folders or `path#section`, separated by `;`, `,` or spaces with paths containing spaces quoted. On a `STARTED` task it reserves the area, so others ask before editing; other states record intent only. `requires=[...]` lists task ids that must finish first (finished tasks leave the file); `required_by=[...]` is the reverse edge and never blocks the item; an id in `intersects=[...]` marks a peer and implies the same id in `requires=`, so do not write the same id in both id lists; `ws status` shows which tasks are ready. Keep the line current as you work (`session-state.md`).
- `BLOCKED` needs `reason=<words-joined-with-hyphens>`, or `reason=o-xxxx` when it waits on an open item (`_workboard/open-items.md`); the tool writes `<st=BLOCKED>` after `[ID]`. `INCOMPLETE` needs the next action in the text and is written `<st=INCOMPLETE>` by the tool.
- Finished: record the outcome in its owning document, then delete the line here and add a FINISHED line to your log.
- Ids: 4 random hex characters, unused (`grep -r "t-abcd" .`).
- Questions, pending decisions, risks and assumptions are not tasks; they go in `_workboard/open-items.md`.


## Tasks

- [t-0000] Example: write the kickoff summary
