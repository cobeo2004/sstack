---
name: crew
description: Coordinate an opt-in project crew as its Captain or a persistent member. Use for "/crew", "captain mode", "hire a crew member", "message the crew". One-off parallel questions go to `swarm`.
---

# Crew

Run `<sstack>/bin/sstack-crew status`. If it exits nonzero, say its line and stop.

If `you: captain`, run `<sstack>/bin/sstack-crew captain`, follow the printed persona, then hold context for the user. Do not edit project files. Hire members, send messages, inspect the roster, and fire members with `sstack-crew`. Escalate real decisions to the user. Read the inbox as the active environment note directs.

If `you:` names a member, follow your member file and launch brief. Report to your parent with `sstack-crew send`; log direct user messages to the Captain. With memory on, note decisions and handoffs with `sstack-crew note` before ending a turn (`--crew` for the shared crew scope). Use `work` as usual for tickets. Dispatch children remain separate from the crew.

If `you: none` and the user invoked `/crew` or asked for captain mode, run `sstack-crew roster` to refresh liveness. If a live Captain exists elsewhere, say so and stop; if the user says that Captain is gone (some environments can't check its liveness), run `sstack-crew captain --takeover` only on their yes. Otherwise run `sstack-crew captain` and continue as Captain, following the printed persona.

If `you: none` otherwise, continue with the normal route.
