# AIGER verifier benchmark

The candidate verified **23 of 24** held-out instances. Berkeley ABC PDR verified **22 of 24**. Both verified 21 instances. Across the two engines, all 24 instances had a validated answer. The candidate used more peak memory overall.

## Held-out results

| Family | Candidate verified | ABC verified | Candidate total (s) | ABC total (s) | Candidate peak (MiB) | ABC peak (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| disconnected_bank | 6/6 | 6/6 | 0.564 | 0.796 | 15.1 | 21.8 |
| enable_counter | 6/6 | 4/6 | 1.492 | 2.649 | 94.1 | 57.1 |
| mirrored_feedback | 5/6 | 6/6 | 1.574 | 0.971 | 104.8 | 40.6 |
| token_boundary | 6/6 | 6/6 | 0.593 | 0.877 | 16.5 | 46.2 |
| Total / maximum | 23/24 | 22/24 | 4.222 | 5.293 | 104.8 | 57.1 |

The median paired ABC/candidate elapsed-time ratio on the 21 commonly verified instances was **1.39×**.

### Family outcomes

- **Enable counter benefited on coverage.** The candidate replayed the width-8 and width-11 violations at frames 255 and 2,047. ABC timed out on both. The candidate had the higher memory peak for this family.
- **Mirrored feedback regressed on coverage and cost.** ABC proved the width-10 safe instance. The candidate's reset-literal pass dropped all 20 literals. Its breadth-first search reached 123,336 allocated BDD nodes at depth one and hit the 250,000-node cap in the next image. Both verified the other five instances.
- **Token boundary and disconnected bank tied on coverage.** Each engine verified all six instances in each family. The candidate recorded lower total elapsed time and peak RSS for both. The disconnected-bank candidate traces show four live latches at every width.
- **No instance remained unsolved by both engines.** The three engine-specific UNKNOWN results and their traces are retained in the archive.

### Resource accounting

- One serial, shuffled run with seed 1847. Each attempt used a 1.0 s wall deadline and a 128 MiB virtual-address limit (Linux RLIMIT_AS) per worker phase. Python search and proof checking also used a 250,000-node cap per BDD manager.
- Total time sums the full verifier CLI elapsed time for every attempt, including failures, Python startup, input parsing, preprocessing, solving, certificate generation, validation, and result output. The harness times from process launch through exit. The deadline is enforced inside that invocation and starts at verifier entry, so an outer measurement can exceed 1.0 s by startup, scheduling, and exit overhead. Input generation and the subsequent standalone audit are outside the attempt. Audit costs are recorded separately.
- Peak memory is the largest Linux wait4 RSS high-water mark of any solver/validation worker phase. ABC and its validator run sequentially. The common supervisor and harness are outside this RSS number. The memory cap is an address-space cap.
- WSL2 Ubuntu 24.04, Linux 6.18.33.2, Intel Core i9-14900HX, Python 3.12.3. Berkeley ABC was the distro yosys-abc 0.33-5build2 executable. The source and binary fingerprints are in frozen.sha256.
- The four held-out families are deterministic synthetic circuits with three sizes and one safe and one unsafe variant per size. None of these families was used for the development runs. All benchmark instances use one legacy binary output and zero-initialized latches. No external hardware corpus or multi-host reproducibility measurement is included. The runtime comparison applies to this suite and machine.

## Development exploration and failures

The development suite contains noisy guards, delays, and counter markers. The unpruned forward-search ablation and the candidate each verified 18/18 at 0.75 s and 128 MiB. The in-house PDR prototype verified 17/18. Its width-9 unsafe counter marker timed out.

Reset-literal traces showed that the candidate could prove the guarded and marker-safe cases before computing a reachable image. Counterexample traces required real traversal, so the candidate retained exact layer-based reachability and predecessor reconstruction. The final candidate also checks frame zero before building transition partitions. ABC's development run verified 16/18. The width-6 and width-9 unsafe counter markers timed out.

The first ABC adapter smoke test preferred the dumped PLA over the actual trace. ABC wrote a last-frame PLA on UNSAFE as well as a counterexample. Original-design validation rejected that PLA, so the verifier returned UNKNOWN. The adapter now prefers a concrete trace and still replays it. The observed failure and the full retained development ledgers are in the archive.

## Validation and artifacts

The differential tests evaluated 200 small random circuits with an exhaustive interpreter, then compared both the candidate and in-house PDR in ASCII and binary form. The suite also tested malformed certificates, hash binding, safety selection, binary deltas, and wall timeout handling. All four test methods passed.

Each run directory contains its input manifest, every attempted result, per-attempt output traces, and certificates for conclusive answers. The held-out results ledger records both the within-budget validation and the standalone audit outcome for each answer.
