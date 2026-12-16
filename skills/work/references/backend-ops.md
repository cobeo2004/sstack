# Backend ops checklist

Load when a change touches an HTTP handler, job, queue, outbox, downstream call or stored state.

## Input at the boundary

- [ ] Parse the request body and query into a typed value at the boundary; handlers take the parsed type, never raw dicts or strings.
- [ ] Reject unknown or malformed input with a 4xx; never coerce silently.
- Check: a test sends malformed input and gets a 4xx, not a 500 or a coerced success.

## Authorization

- [ ] Scope the query to the tenant in the query itself (`WHERE tenant_id = ?`), not a filter after loading rows.
- [ ] Check object ownership at the data access for every read and write.
- Check: a request with another tenant's id is refused and the query never returns the row.

## Idempotency

- [ ] Store the idempotency key with the result in the same row or transaction; a repeat returns the stored result, not a second effect.
- Check: replaying the same key twice performs the effect once.

## State change and outbox

- [ ] Write the outbox row in the same transaction as the state change.
- Check: a transaction rollback leaves neither the state change nor the outbox row.

## Errors

- [ ] Return RFC 9457 `application/problem+json` with a stable `type`, `title`, `status` and `detail`; no stack traces, SQL, paths or internal IDs.
- Check: a forced failure has `application/problem+json` and no internals.

## Downstream calls

- [ ] A timeout on every downstream call, a total budget across retries, bounded retries with jitter on idempotent calls only.
- Check: a hanging downstream hits the timeout inside the budget; a non-idempotent call is never retried.
