"""Generate fixed development/held-out families and retain every benchmark attempt."""

import argparse
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
VERIFIER = HERE / "verifier.py"


class Circuit:
    def __init__(self, count_inputs, count_latches):
        self.inputs = [2 * (i + 1) for i in range(count_inputs)]
        self.latches = [2 * (count_inputs + i + 1) for i in range(count_latches)]
        self.gates = []
        self.updates = list(self.latches)
        self.resets = [0] * count_latches
        self.bad = 0
        self.constraints = []

    def and_(self, a, b):
        if a == b or b == 1:
            return a
        if a == 1:
            return b
        if not a or not b or a == b ^ 1:
            return 0
        result = 2 * (len(self.inputs) + len(self.latches) + len(self.gates) + 1)
        self.gates.append((result, max(a, b), min(a, b)))
        return result

    def or_(self, a, b):
        return self.and_(a ^ 1, b ^ 1) ^ 1

    def xor(self, a, b):
        return self.or_(self.and_(a, b ^ 1), self.and_(a ^ 1, b))

    def fold(self, operation, values, identity):
        for value in values:
            identity = operation(identity, value)
        return identity

    def any(self, values):
        return self.fold(self.or_, values, 0)

    def all(self, values):
        return self.fold(self.and_, values, 1)

    def encode(self, binary=False, legacy=False):
        n, m, g = len(self.inputs), len(self.latches), len(self.gates)
        if legacy and (self.constraints or any(self.resets)):
            raise ValueError("legacy export requires zero resets and no constraints")
        header = f'{"aig" if binary else "aag"} {n + m + g} {n} {m} {int(legacy)} {g}'
        if not legacy:
            header += f" 1 {len(self.constraints)}"
        text = [header]
        if not binary:
            text += list(map(str, self.inputs))
        for node, update, reset in zip(self.latches, self.updates, self.resets):
            prefix = "" if binary else f"{node} "
            suffix = "" if reset == 0 else f" {node if reset is None else reset}"
            text.append(f"{prefix}{update}{suffix}")
        text += list(map(str, (self.bad, *self.constraints)))
        if not binary:
            text += [" ".join(map(str, gate)) for gate in self.gates]
        result = bytearray(("\n".join(text) + "\n").encode())
        if binary:
            for literal, left, right in self.gates:
                for delta in (literal - left, left - right):
                    while delta >= 128:
                        result.append(128 | (delta & 127))
                        delta >>= 7
                    result.append(delta)
        return bytes(result)


def noisy_guard(width, unsafe):
    c = Circuit(width, width + 2)
    first, second, *noise = c.latches
    c.updates = [c.inputs[0], first if unsafe else first ^ first, *c.inputs]
    c.bad = c.or_(c.and_(second, first), c.and_(second, c.any(noise)))
    return c


def delay(width, unsafe):
    c = Circuit(1, width + 1)
    *pipe, shadow = c.latches
    c.updates = [c.inputs[0], *pipe[:-1], pipe[-1] if unsafe else shadow]
    c.bad = c.and_(pipe[-1], shadow)
    return c


def increment(c, bits, enable=1):
    updates = []
    carry = enable
    for bit in bits:
        updates.append(c.xor(bit, carry))
        carry = c.and_(bit, carry)
    return updates


def counters(width, unsafe):
    c = Circuit(0, width + 1)
    *bits, marker = c.latches
    carry = c.all(bits)
    c.updates = increment(c, bits) + [carry if unsafe else 0]
    c.bad = c.and_(marker, c.any(bit ^ 1 for bit in bits))
    return c


def token_boundary(width, unsafe):
    c = Circuit(1, width + 1)
    token = c.latches
    injection = c.and_(c.inputs[0], c.any(token) ^ 1)
    c.updates = [injection, *token[:-1]]
    if unsafe:
        c.updates[-1] = c.or_(token[-2], token[0])
    c.bad = c.any(c.and_(a, b) for i, a in enumerate(token) for b in token[i + 1:])
    return c


def mirrored_feedback(width, unsafe):
    c = Circuit(width, 2 * width)
    left, right = c.latches[:width], c.latches[width:]
    for bank in (left, right):
        c.updates[0 if bank is left else width:width if bank is left else 2 * width] = [
            c.xor(bank[(i + 1) % width], signal) for i, signal in enumerate(c.inputs)
        ]
    if unsafe:
        c.updates[-1] = c.updates[-1] ^ 1
    c.bad = c.any(c.xor(a, b) for a, b in zip(left, right))
    return c


def enable_counter(width, unsafe):
    c = Circuit(1, 2 * width)
    slow, fast = c.latches[:width], c.latches[width:]
    c.updates = increment(c, slow, c.inputs[0]) + increment(c, fast, 1)
    c.bad = c.all(slow)
    if not unsafe:
        # The auxiliary counter is syntactically present but its state is irrelevant.
        auxiliary = c.any(fast)
        c.bad = c.and_(c.bad, c.and_(auxiliary, auxiliary ^ 1))
        # Force a nontrivial safety obligation on slow using an unreachable
        # assignment of the highest bit and an explicit zero update.
        c.updates[width - 1] = 0
        c.bad = c.all(slow)
    return c


def disconnected_bank(width, unsafe):
    c = Circuit(width, width + 4)
    red, green, red_shadow, green_shadow, *noise = c.latches
    c.updates = [c.inputs[0], c.inputs[1], c.inputs[0], c.inputs[1], *c.inputs]
    if unsafe:
        c.updates[3] ^= 1
    c.bad = c.or_(c.xor(red, red_shadow), c.xor(green, green_shadow))
    return c


MATRICES = {
    "dev": {
        "noisy_guard": (noisy_guard, (3, 10, 18)),
        "delay": (delay, (4, 12, 22)),
        "counter_marker": (counters, (3, 6, 9)),
    },
    "heldout": {
        "token_boundary": (token_boundary, (4, 8, 15)),
        "mirrored_feedback": (mirrored_feedback, (3, 6, 10)),
        "enable_counter": (enable_counter, (4, 8, 11)),
        "disconnected_bank": (disconnected_bank, (8, 20, 40)),
    },
}


def generate(directory, suite):
    directory.mkdir(parents=True, exist_ok=True)
    manifest = []
    for family, (build, sizes) in MATRICES[suite].items():
        for size in sizes:
            for unsafe in (False, True):
                name = f"{family}-{size:02d}-{'unsafe' if unsafe else 'safe'}"
                design = build(size, unsafe).encode(binary=True, legacy=True)
                path = directory / f"{name}.aig"
                path.write_bytes(design)
                manifest.append({"name": name, "family": family, "width": size,
                                 "expected": "UNSAFE" if unsafe else "SAFE",
                                 "sha256": hashlib.sha256(design).hexdigest(), "file": path.name})
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify(path, engine, seconds, memory, nodes, check=None):
    command = [
        sys.executable, str(VERIFIER), str(path), "--engine", engine,
        "--seconds", str(seconds), "--memory-mib", str(memory), "--node-limit", str(nodes),
    ]
    if check:
        command.extend(("--check", str(check)))
    started = time.monotonic()
    run = subprocess.run(command, capture_output=True, text=True)
    elapsed = time.monotonic() - started
    report = json.loads(run.stdout) if run.stdout.strip() else {"status": "UNKNOWN", "reason": "no result"}
    return report, run.stderr, elapsed, run.returncode


def execute(args):
    folder = args.out
    folder.mkdir(parents=True, exist_ok=True)
    inputs = folder / "instances"
    manifest = generate(inputs, args.suite)
    attempt_order = [(entry, engine) for entry in manifest for engine in args.engines]
    if args.shuffle:
        random.Random(args.shuffle).shuffle(attempt_order)
    with (folder / "results.jsonl").open("x", encoding="utf-8") as out:
        for entry, engine in attempt_order:
            path = inputs / entry["file"]
            result, trace, elapsed, code = verify(path, engine, args.seconds, args.memory_mib, args.node_limit)
            stem = f'{entry["name"]}.{engine}'
            (folder / f"{stem}.trace").write_text(trace, encoding="utf-8")
            certified = False
            external = None
            if result["status"] in ("SAFE", "UNSAFE"):
                certificate = folder / f"{stem}.json"
                certificate.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                external, log, _, _ = verify(path, engine, args.seconds, args.memory_mib, args.node_limit, certificate)
                (folder / f"{stem}.check.trace").write_text(log, encoding="utf-8")
                certified = external["status"] == "VALID"
                if certified and result["status"] != entry["expected"]:
                    raise RuntimeError(f"{stem}: certified result contradicts generator expectation")
            row = {
                **entry, "engine": engine, "status": result["status"], "verified": certified,
                "reason": result.get("reason"), "worker_wall_seconds": result.get("wall_seconds"),
                "end_to_end_seconds": elapsed, "peak_rss_kib": result.get("peak_rss_kib"),
                "exit_code": code, "external_check": external,
            }
            out.write(json.dumps(row) + "\n")
            out.flush()
            print(stem, row["status"], "verified" if certified else row["reason"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=MATRICES)
    parser.add_argument("out", type=Path)
    parser.add_argument("--engines", nargs="+", choices=("candidate", "reach", "pdr", "abc"),
                        default=["candidate", "pdr"])
    parser.add_argument("--seconds", type=float, default=1.0)
    parser.add_argument("--memory-mib", type=int, default=128)
    parser.add_argument("--node-limit", type=int, default=250_000)
    parser.add_argument("--shuffle", type=int, default=1847)
    args = parser.parse_args()
    execute(args)


if __name__ == "__main__":
    main()
