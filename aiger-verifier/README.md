# AIGER safety verifier

Run on Linux with Python 3.10 or later. The verifier and certificate checker use only the Python standard library. The fixed comparison baseline also requires Berkeley ABC. The recorded run used Ubuntu's existing `/usr/bin/yosys-abc`.

```bash
python3 verifier.py design.aig --kind bad --property 0 --seconds 5 --memory-mib 128 > result.json
python3 verifier.py design.aig --kind bad --property 0 --check result.json
python3 test_verifier.py
```

The verifier prints one JSON object to stdout and progress events to stderr. `SAFE` and `UNSAFE` mean that the certificate has passed validation. `UNKNOWN` includes a reason such as a wall timeout, BDD node limit, or input error. A separate check prints `VALID` or exits with a nonzero status. Give the checker the same property selection as the solver and a budget sufficient for validation.

The input may be ASCII `.aag` or binary `.aig`. Select a zero-based bad-state property with `--kind bad` or a zero-based output with `--kind output`. A high output is a violation. The default `--kind auto` uses the bad-state section when present and otherwise uses the outputs. The parser supports zero, one, and nondeterministic latch resets. Every environment constraint must hold at every frame through the violation. Justice and fairness records are parsed and have no effect on finite safety witnesses. The verifier checks safety properties.

## Certificates

- **SAFE** contains a Boolean decision diagram over original latch ordinals. IDs 0 and 1 represent false and true. Node `k + 2` is entry `k` in `nodes`, with `[latch_index, low_child, high_child]`. The checker tests initiation, preservation on every allowed transition, and exclusion of the bad condition for every allowed input. It builds these checks from the original circuit, including latches omitted by cone reduction.
- **UNSAFE** contains a concrete initial latch vector and one concrete primary-input vector per frame through the final bad frame. The checker evaluates the original gates and synchronous updates, verifies the reset and constraint conditions, and checks the violation at the final frame.
- The checker also requires a matching original-file SHA-256 and property selection. It runs without calling the search algorithm or ABC.

## Search

The candidate first computes the closed cone of the bad literal and environment constraints, traversing relevant latch updates recursively. It tries an inductive conjunction of reset literals, dropping literals that do not survive an allowed transition. If this fails, it explores the exact projected reachable set with partitioned BDD image computation. An image existentially quantifies old variables at their last use. A fixed point yields the invariant. Reaching a bad state yields a trace by reconstructing predecessors from the saved layers. `--engine reach` is the development ablation without cone reduction or the reset-literal proof pass. `--engine pdr` is an auxiliary in-house IC3/PDR implementation used during development.

## Benchmark

```bash
python3 bench.py dev my-dev --engines reach candidate pdr abc --seconds 0.75
python3 bench.py heldout my-heldout --engines candidate abc --seconds 1 --memory-mib 128 --shuffle 1847
```

Choose new output directories because the harness preserves the existing results ledger. Benchmark inputs are generated deterministically before measurement. Attempts run serially in a seeded order. The ABC adapter uses a single zero-reset property in legacy binary AIGER, which is exactly the format of the benchmark inputs. It keeps ABC's PDR heuristics and seed at their defaults and asks ABC to export its invariant or counterexample. The candidate supports the extended safety input formats described above.

Each timed attempt includes reading and parsing the design, any preprocessing, solving, certificate conversion, and validation. The separate replay/check pass is an audit and has its own recorded time and peak RSS under the same limits. It is unnecessary for the verifier to issue an answer because an equivalent check has already run within the timed attempt. The results include total elapsed CLI time and Linux `wait4` peak resident set size for the largest sequential worker phase. The supervisor enforces the same wall deadline and per-phase address-space limit for both engines. See `REPORT.md` for the observed results and the scope of the measurements.

## References

- [AIGER formats and tools](https://fmv.jku.at/aiger/)
- [AIGER 1.9 semantics](https://fmv.jku.at/papers/BiereHeljankoWieringa-FMV-TR-11-2.pdf)
- [Berkeley ABC PDR and AIGER 1.9 preprocessing](https://github.com/berkeley-abc/abc/issues/281)
