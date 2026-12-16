# Migrations checklist

Load when a change alters a schema, stored data or a stored format that existing writers or readers depend on.

## Stages and ways back

- [ ] Every stage names its check and its way back; a stage with neither is not ready.
- Check: the plan table names a command to advance and a rollback or revert path per stage.

## Backfill

- [ ] Backfill in batches, resumable from a recorded cursor; each batch is idempotent.
- [ ] Compare row counts and a checksum of the new and old representation before advancing.
- Check: stopping the backfill mid-way and rerunning finishes without duplicates; counts and checksum match.

## Locks and indexes

- [ ] Measure lock time and index build time on production-sized data; build indexes concurrently or online where the store allows.
- Check: the longest lock and index build are measured and inside the maintenance window.

## Contract

- [ ] Contract (drop old columns, paths or writes) only after one full release with no old reads.
- Check: the old-reads log or metric shows zero for one full release.

## Writer fencing

- [ ] The store atomically refuses old writers (a version or epoch check in the same write); a flag in the app is not a fence.
- [ ] Rehearse: pause an old writer mid-write, cut over, resume it, and show its write is refused.
- Check: the resumed old writer's write fails and the newer row is intact.
