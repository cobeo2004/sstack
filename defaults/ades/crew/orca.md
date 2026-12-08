## Crew

Crew members should run in the Captain's Run; joining that Run has not been verified against a live CLI. Read the inbox with `orca orchestration check --wait`, which blocks until mail arrives. Enable orchestration in Settings → Experimental; see [orchestration](https://orca.dev/docs/cli/orchestration). A delivered message is stored, not necessarily read. Worker joining and message flags were checked against docs, not a live CLI; verify them in your environment.

With `[memory]` on, members note decisions and handoffs with `sstack-crew note "…" --as <name>` before ending a turn; the Captain's notes go to the crew scope.
