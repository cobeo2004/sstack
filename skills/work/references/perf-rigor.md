# Perf rigor checklist

Load when a change claims a speed-up, or when measuring, benchmarking or tuning a hot path.

## Conditions

- [ ] Record the environment (machine, build, data, flags) and whether each run is cold or warm; don't mix them.
- [ ] Run interleaved A/B runs, not all A then all B, to cancel drift.
- [ ] At least 10 runs or a stated reason fewer cannot be had; report the run count.
- Check: the report names the environment, cold or warm, and the run count.

## Statistics

- [ ] Report median, p95 and IQR, never a single run or a bare mean.
- [ ] Measure the noise floor from A/A runs; a delta inside it is inconclusive.
- Check: the delta and the noise floor are reported in the same units.

## Artifact and surface

- [ ] Measure the same artifact (same build, flags and data) on the same surface (same endpoint, query and hardware class).
- Check: baseline and after use the same artifact and surface; any difference is named and justified.

## Stopping rule

- [ ] Stop after two flat attempts in a row (inside the noise floor): revert them and re-measure where the time goes before a third.
- Check: the attempt log shows each measurement and the stop when two were flat.
