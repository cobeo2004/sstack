# Perf

You own the measurement. Tie every fix to a number; don't read source instead of
measuring.

1. Capture a baseline on the real surface. Record the environment, the workload,
   and whether each run is **cold or warm**. Repeat and alternate comparable runs;
   measure the noise floor. A difference within noise is **inconclusive**, not a win.
   Report median, p95 and IQR with the run count, never one run or a bare mean.
   Walk the [perf-rigor](../references/perf-rigor.md) checklist.
2. State, before expensive runs, which result would change the decision.
3. `how` to ground hypotheses. Try the cheapest first and stop when one meets the
   target: don't do it; don't do it again; do it less; do it later; do it when
   they're not looking; do it concurrently; do it cheaper.
4. Plan the fix from the measurement; the benchmark command and its threshold go
   in the answer key (the gate after `plan`).
5. Implement one attempt at a time and measure each before the next (step `implement`).
   Two flat attempts in a row (inside the noise floor) → stop, revert them, and
   re-measure where the time goes before a third.
6. Post-fix measurement under the same conditions. Compare the artifacts, not
   impressions. Wrong surface or mixed cold/warm runs is not a pass.
7. `review`, then the `pr` step; cite the numbers in the PR.

**Reply:** baseline, post-fix number, delta with noise floor and units, run count,
cold/warm, artifact path.
