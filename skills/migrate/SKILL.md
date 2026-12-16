---
name: migrate
description: Run a migration or codebase-wide sweep to a provable end - replace an API, library or pattern everywhere, or change a schema or stored data with expand, backfill, verify, cutover and contract. Use for "migrate from X to Y", "replace every use of", "schema migration", "backfill", "deprecate and remove". A restructure inside one module is `work`; only asking what a change touches is `code-graph`.
---

# migrate

A migration ends when a proof says it is over, not when the last obvious edit lands. Define the
done-search first, sweep in batches, and keep stored data on a staged path with a way back.

## 1. Done-search

- Agree on a command whose *empty output* proves the end, e.g. `git grep -n 'old_api'` exiting 1.
  Exclude the ban-lint config file and the residue ledger themselves, or the ban rule matches its
  own definition forever.
- Show that the search finds today's uses first: run it before any edit and count the hits. A
  search that never matched proves nothing.
- Put the command in the plan and run it after every batch; log the count.
- Check: the search reports a non-zero count today and the plan names it as the exit condition.

## 2. Recall audit, before code

- Find every form the old thing can take before writing the sweep:
  - aliases, re-exports and wrappers;
  - dynamic access and reflection (`getattr`, string keys, DI, registry lookup);
  - strings in config, templates, migrations and docs;
  - generated code and build artifacts;
  - external clients and other repos consuming the same contract.
- Add each finding to the done-search or the residue ledger; an uninventoried form is a hidden
  leftover.
- Check: each of the five forms is named with its search or marked `none: <reason>`.

## 3. Ban lint

- Add a lint rule that forbids the old form, with an allow-list that may only shrink. Keep its
  config file out of the done-search (Section 1), or the rule matches itself forever.
- Commit the lint rule first, before any migration batch, so new uses cannot land behind the
  sweep. A check that is not in the repo is not a ban.
- Check: the lint fails on a known old use and passes on the new form.

## 4. Batches

- Do one verified batch at a time; run the tests for that batch, then log the done-search count
  after each.
- **Two flat batches in a row → stop** and rethink the search or the approach. A flat count
  means the search misses a form, not that the work is done.
- Check: every batch logs tests passed and the done-search count; no two flat counts pass
  without a rethink.

## 5. Residue ledger

| location | state | reason | owner | expiry |
|---|---|---|---|---|
| `file:line` or path | `blocked`, `skipped` or `exception` | why it cannot move yet | who removes it | date or release |

- Done means the done-search prints empty output, or every remaining hit is a row in the ledger.
- An expired row is a failure, not a note. Re-check every row before declaring done.
- Check: every remaining hit appears in the ledger with an owner and an unexpired date.

## 6. Stored data

Keep a five-column stage table in the plan:

| stage | reads | writes | check to advance | way back |
|---|---|---|---|---|
| expand | old | old + new | new schema/column exists and old path still works | drop new |
| dual-write | old | old + new | both writes agree, no errors | stop new writes |
| backfill | old | old + new | row count and checksum match | stop, old intact |
| verify | old | old + new | sampled and full checks pass | keep old, fix backfill |
| cutover | new | new | reads from new are green, zero old reads | forward-fix, or fence/pause new writes, finish reverse-backfill through the last committed write, verify parity, then lift old fence and switch reads |
| contract | new | new | one full release with no old reads | restore old (needs backup) |

- If instant read-rollback is required, keep dual-writing `old + new` during cutover until contract.
- Follow [migrations](../work/references/migrations.md) for batching, locks and fencing checks.
- Check: every stage has its check and its way back; contract comes only after a full release of
  zero old reads.

## 7. Writer fencing

- The store itself must atomically refuse old writers: a version or epoch check in the same
  write, or an equivalent compare-and-swap. A flag in the app is not a fence; an old process
  that is still running will write past it.
- Check: an old writer attempting a write after cutover gets a refused write from the store.

## 8. Rehearsal

- Before trusting the fence, pause an old writer mid-write, cut over, resume it, and show its
  write is refused. Record the output.
- Check: the rehearsal shows the resumed old writer rejected and the new data intact.

## 9. Irreversible steps

- Any step that cannot be undone (dropping columns, deleting old data, publishing a breaking
  contract) needs the user's explicit yes before it runs.
- Check: the plan marks irreversible steps and records the user's yes.

---
Adapted from Liam-SKILL.MD (Lelekhoa1812, MIT), rewritten.
