# Security taint checklist

Load when reviewing code for injection, unsafe input handling, authorization or secret exposure.

## Sources

- [ ] List every untrusted source: request params, body, headers and cookies, file uploads, webhooks, message payloads, environment and config, third-party API responses, database rows written earlier by users.
- Check: each source has a `file:line`.

## Sinks by class

- [ ] Name the class of every candidate sink: SQL, shell, path, HTML, URL fetch, deserialization, template, log.
- Check: each candidate sink is assigned one class.

## Sanitizer matches sink

- [ ] A sanitizer must match its sink (HTML escaping is not shell quoting; a path check is not a SQL parameter).
- Check: the sanitizer at each hop is valid for the final sink's class.

## Second-order flows

- [ ] Trace data stored in the database, cache, queue or logs and read again later; a value that round-tripped is still untrusted.
- Check: each stored field rewritten to a sink is traced from its write.

## Authorization per object

- [ ] Authorization is checked per object and per tenant at the data access, not only at the route.
- Check: a direct object-reference request is refused for another owner or tenant.

## Trace it or drop it

- [ ] Trace source to each transform to sink with `file:line` at every hop; a break in the chain means drop the finding.
- [ ] Secrets: report `file:line` and the rule type only; never a value, part of one, hash or length.
- Check: every finding has a complete chain; every secret finding has no value.
