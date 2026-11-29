---
kind: canon
description: Register of options that were considered and rejected, with the reason, so agents and people do not re-propose them.
---
# Rejected options
Format: `- [r-<4 hex>] src=<decision or source path> <option> — <why rejected>`. Nothing but the id goes inside `[ID]`; older trailing id forms still work.
Add a line when an option is explicitly rejected. Remove a line only if the reason no longer holds, and say why in the commit message.


## Register

- [r-0000] src=_steering/.yask/conventions.md Example: sequential decision numbers — collide when two branches create the next one
