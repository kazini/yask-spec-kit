---
kind: canon
description: Milestones in date order. One line each; tasks reference them with ms=m-xxxx. Outcomes, not activities.
---
# Roadmap
One line per milestone: `- [m-xxxx] due=YYYY-MM-DD <outcome>`. Older trailing id forms still work. New id: `ws id m`. Create this file with `ws scaffold docs/roadmap.md --apply`. Add `<st=DONE>` after the bracket when a milestone is done; open needs no label. Tasks join a milestone with `ws task add "..." --ms m-xxxx`. `ws status` shows each open milestone, its open tasks and whether it is overdue.

If a milestone moves, say why in `status_log.md` or a decision record; this file holds only where things stand.


## Milestones
