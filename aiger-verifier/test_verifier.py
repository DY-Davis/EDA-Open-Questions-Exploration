"""Differential checks using an exhaustive interpreter of the generator model."""

import contextlib
import hashlib
import io
import itertools
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from bench import Circuit
from verifier import BDD, Symbolic, forward, pdr, read_design, validate


def explicit(circuit):
    initial = itertools.product(*[(0, 1) if bit is None else (bit,) for bit in circuit.resets])
    visited = set(initial)
    queue = list(visited)
    seen_inputs = list(itertools.product((0, 1), repeat=len(circuit.inputs)))
    for state in queue:
        for inputs in seen_inputs:
            values = {0: 0, **dict(zip(circuit.inputs, inputs)), **dict(zip(circuit.latches, state))}

            def value(literal):
                return values[literal - literal % 2] ^ (literal % 2)

            for output, a, b in circuit.gates:
                values[output] = value(a) and value(b)
            if not all(value(c) for c in circuit.constraints):
                continue
            if value(circuit.bad):
                return "UNSAFE"
            successor = tuple(map(value, circuit.updates))
            if successor not in visited:
                visited.add(successor)
                queue.append(successor)
    return "SAFE"


def random_circuit(rng):
    circuit = Circuit(rng.randrange(4), rng.randrange(5))
    pool = [0, 1, *circuit.inputs, *circuit.latches]
    pool += [x ^ 1 for x in (*circuit.inputs, *circuit.latches)]
    for _ in range(8):
        a, b = rng.choices(pool, k=2)
        result = rng.choice((circuit.and_, circuit.or_, circuit.xor))(a, b)
        pool.extend((result, result ^ 1))
    circuit.updates = rng.choices(pool, k=len(circuit.latches))
    circuit.resets = rng.choices((0, 1, None), k=len(circuit.latches))
    circuit.constraints = rng.choices(pool, k=rng.randrange(3))
    circuit.bad = rng.choice(pool)
    return circuit


class VerificationTests(unittest.TestCase):
    def test_exhaustive_differential(self):
        rng = random.Random(69189)
        with contextlib.redirect_stderr(io.StringIO()):
            for index in range(200):
                circuit = random_circuit(rng)
                expected = explicit(circuit)
                for binary in (False, True):
                    design = read_design(circuit.encode(binary=binary), 0, "auto")
                    for engine in ("candidate", "pdr"):
                        with self.subTest(case=index, binary=binary, engine=engine):
                            live = design.cone() if engine == "candidate" else None
                            model = Symbolic(design, BDD(10_000), live)
                            status, cert = forward(model, True) if live is not None else pdr(model)
                            self.assertEqual(status, expected)
                            validate(design, status, cert, 10_000)

    def test_invalid_certificates(self):
        circuit = Circuit(1, 1)
        circuit.bad = circuit.latches[0]
        circuit.constraints = [circuit.inputs[0]]
        design = read_design(circuit.encode(), 0, "bad")
        with self.assertRaisesRegex(ValueError, "permits a bad"):
            validate(design, "SAFE", {"root": 1, "nodes": []}, 1_000)
        with self.assertRaisesRegex(ValueError, "constraint"):
            validate(design, "UNSAFE", {"initial": [0], "inputs": [[0]]}, 1_000)
        with self.assertRaisesRegex(ValueError, "last frame"):
            validate(design, "UNSAFE", {"initial": [0], "inputs": [[1]]}, 1_000)
        circuit.updates[0] = 1
        design = read_design(circuit.encode(binary=True), 0, "bad")
        with self.assertRaisesRegex(ValueError, "not inductive"):
            validate(design, "SAFE", {"root": 2, "nodes": [[0, 1, 0]]}, 1_000)

    def test_binary_delta_ascii_order_and_property_selection(self):
        circuit = Circuit(90, 0)
        circuit.bad = circuit.and_(circuit.inputs[0], circuit.inputs[-1])
        binary = read_design(circuit.encode(binary=True), 0, "bad")
        self.assertEqual(binary.bad, 182)
        design = read_design(b"aag 3 1 0 1 2\n2\n6\n6 4 2\n4 2 2\n", 0, "output")
        self.assertEqual(list(design.gates), [2, 3])
        extended = b"aag 0 0 0 1 0 2\n1\n1\n0\n"
        self.assertEqual(read_design(extended, 1, "auto").bad, 0)
        self.assertEqual(read_design(extended, 0, "output").bad, 1)
        mixed = b"aag 0 0 0 0 0 1 0 1 1\n1\n1\n0\n0\n"
        design = read_design(mixed, 0, "bad")
        self.assertEqual(explicit(Circuit(0, 0)), "SAFE")
        status, _ = forward(Symbolic(design, BDD(1_000)), True)
        self.assertEqual(status, "UNSAFE")

    def test_cli_hash_binding_and_wall_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            original = folder / "design.aag"
            certificate = folder / "certificate.json"
            data = Circuit(0, 0).encode()
            original.write_bytes(data)
            cmd = [sys.executable, str(Path(__file__).with_name("verifier.py")), str(original)]
            good = subprocess.run(cmd, capture_output=True, check=True, text=True)
            result = json.loads(good.stdout)
            self.assertEqual(result["status"], "SAFE")
            self.assertEqual(result["design_sha256"], hashlib.sha256(data).hexdigest())
            certificate.write_text(good.stdout, encoding="utf-8")
            original.write_bytes(data + b"c\nchanged bytes\n")
            rejected = subprocess.run([*cmd, "--check", str(certificate)], capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("hash mismatch", rejected.stdout)
            timed = subprocess.run([*cmd, "--seconds", "0.0000001"], capture_output=True, check=True, text=True)
            self.assertEqual(json.loads(timed.stdout)["reason"], "wall timeout")


if __name__ == "__main__":
    unittest.main(verbosity=2)
