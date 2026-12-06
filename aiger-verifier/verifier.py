"""Budgeted AIGER safety checking and standalone certificate validation."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import sys
import time
from dataclasses import dataclass


ENTRY_TIME = time.monotonic()


class Budget(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass
class Design:
    inputs: list
    latches: list
    updates: list
    resets: list
    gates: dict
    bad: int
    constraints: list

    def step(self, state, inputs):
        values = {0: False}
        values.update(zip(self.inputs, inputs))
        values.update(zip(self.latches, state))

        def evaluate(literal):
            return values[literal // 2] ^ bool(literal & 1)

        for node, (left, right) in self.gates.items():
            values[node] = evaluate(left) and evaluate(right)
        return (
            all(map(evaluate, self.constraints)),
            evaluate(self.bad),
            tuple(map(evaluate, self.updates)),
        )

    def cone(self):
        dependencies = {}
        for node, update in zip(self.latches, self.updates):
            dependencies[node] = (update,)
        dependencies.update(self.gates)
        live = set()
        pending = [self.bad, *self.constraints]
        while pending:
            node = pending.pop() // 2
            if node and node not in live:
                live.add(node)
                pending.extend(dependencies.get(node, ()))
        return live


def read_design(data, index, kind):
    stream = io.BytesIO(data)
    header = stream.readline().split()
    require(6 <= len(header) <= 10 and header[0] in (b"aag", b"aig"), "invalid AIGER header")
    binary = header[0] == b"aig"
    fields = list(map(int, header[1:]))
    maximum, ni, nl, no, na, nb, nc, nj, nf = fields + [0] * (9 - len(fields))
    require(all(n >= 0 for n in fields), "negative AIGER count")
    require(maximum >= ni + nl + na and (not binary or maximum == ni + nl + na), "invalid variable count")

    def integers(low, high, bound=2 * maximum + 1):
        parts = stream.readline().split()
        require(low <= len(parts) <= high, "missing or malformed AIGER record")
        values = list(map(int, parts))
        require(all(0 <= value <= bound for value in values), "AIGER value out of range")
        return values

    def positive(literal):
        require(literal > 0 and literal % 2 == 0, "invalid variable definition")
        return literal // 2

    inputs = list(range(1, ni + 1)) if binary else [positive(integers(1, 1)[0]) for _ in range(ni)]
    latches, updates, resets = [], [], []
    for position in range(nl):
        fields = integers(1, 2) if binary else integers(2, 3)
        literal = 2 * (ni + position + 1) if binary else fields.pop(0)
        latches.append(positive(literal))
        updates.append(fields[0])
        reset = fields[1] if len(fields) == 2 else 0
        require(reset in (0, 1, literal), "invalid latch reset")
        resets.append(reset if reset < 2 else None)
    outputs = [integers(1, 1)[0] for _ in range(no)]
    bads = [integers(1, 1)[0] for _ in range(nb)]
    constraints = [integers(1, 1)[0] for _ in range(nc)]
    # Justice and fairness occupy records but do not restrict finite safety witnesses.
    sizes = [integers(1, 1, len(data))[0] for _ in range(nj)]
    liveness = [integers(1, 1)[0] for _ in range(sum(sizes) + nf)]
    properties = bads if kind == "bad" or (kind == "auto" and bads) else outputs
    require(0 <= index < len(properties), "property index out of range")

    def delta():
        value = 0
        for shift in range(0, 70, 7):
            raw = stream.read(1)
            require(bool(raw), "truncated binary gate")
            value |= (raw[0] & 127) << shift
            if raw[0] < 128:
                return value
        raise ValueError("oversized binary gate delta")

    gates = {}
    defined = {0, *inputs, *latches}
    require(len(defined) == 1 + ni + nl, "duplicate input or latch")
    for position in range(na):
        if binary:
            literal = 2 * (ni + nl + position + 1)
            left = literal - delta()
            right = left - delta()
        else:
            literal, left, right = integers(3, 3)
        node = positive(literal)
        require(node not in defined and min(left, right) >= 0, "invalid gate definition")
        if binary:
            require(left // 2 in defined and right // 2 in defined, "invalid binary gate order")
        defined.add(node)
        gates[node] = (left, right)
    require(all(x // 2 in defined for x in (*outputs, *bads, *updates, *constraints, *liveness)), "undefined literal")
    if binary:
        return Design(inputs, latches, updates, resets, gates, properties[index], constraints)
    # ASCII gates may be unordered. A topological sort also rejects cycles.
    ordered = {}
    active = set()

    for root in gates:
        pending = [(root, False)]
        while pending:
            node, expanded = pending.pop()
            if node in ordered or node not in gates:
                require(node in defined, "undefined gate fanin")
            elif expanded:
                ordered[node] = gates[node]
                active.remove(node)
            else:
                require(node not in active, "combinational cycle")
                active.add(node)
                left, right = gates[node]
                pending.extend(((node, True), (right // 2, False), (left // 2, False)))
    return Design(inputs, latches, updates, resets, ordered, properties[index], constraints)


class BDD:
    """Reduced ordered Boolean decision diagrams with a per-manager node limit."""

    def __init__(self, cap):
        self.nodes = [None, None]
        self.unique = {}
        self.cache = {}
        self.cap = cap

    def mk(self, var, low, high):
        if low == high:
            return low
        key = (var, low, high)
        result = self.unique.get(key)
        if result is None:
            if len(self.nodes) >= self.cap:
                raise Budget("BDD node limit")
            result = len(self.nodes)
            self.unique[key] = result
            self.nodes.append(key)
        return result

    def var(self, index):
        return self.mk(index, 0, 1)

    def ite(self, test, yes, no):
        if test == 0 or yes == no:
            return no
        if test == 1 or (yes == 1 and no == 0):
            return yes if test == 1 else test
        key = (test, yes, no)
        result = self.cache.get(key)
        if result is not None:
            return result
        var = min(self.nodes[n][0] for n in key if n > 1)
        lower, upper = [], []
        for node in key:
            if node > 1 and self.nodes[node][0] == var:
                _, low, high = self.nodes[node]
                lower.append(low)
                upper.append(high)
            else:
                lower.append(node)
                upper.append(node)
        result = self.mk(var, self.ite(*lower), self.ite(*upper))
        if len(self.cache) >= 4 * self.cap:
            self.cache.clear()
        self.cache[key] = result
        return result

    def negate(self, node):
        return self.ite(node, 0, 1)

    def both(self, left, right):
        return self.ite(left, right, 0)

    def either(self, left, right):
        return self.ite(left, 1, right)

    def product(self, nodes):
        result = 1
        for node in nodes:
            result = self.both(result, node)
            if not result:
                break
        return result

    def transform(self, root, replace, eliminate=frozenset()):
        cache = {0: 0, 1: 1}

        def walk(node):
            if node not in cache:
                var, low, high = self.nodes[node]
                lo, hi = walk(low), walk(high)
                cache[node] = (
                    self.either(lo, hi) if var in eliminate
                    else self.ite(replace.get(var, self.var(var)), hi, lo)
                )
            return cache[node]

        return walk(root)

    def support(self, root):
        pending, seen, support = [root], set(), set()
        while pending:
            node = pending.pop()
            if node > 1 and node not in seen:
                seen.add(node)
                var, low, high = self.nodes[node]
                support.add(var)
                pending.extend((low, high))
        return support

    def model(self, root):
        require(root != 0, "cannot extract a model from false")
        values = {}
        while root > 1:
            var, low, high = self.nodes[root]
            values[var] = bool(high)
            root = high if high else low
        return values


class Symbolic:
    def __init__(self, design, bdd, live=None):
        self.design, self.bdd = design, bdd
        self.state = {i: 2 * i for i, node in enumerate(design.latches) if live is None or node in live}
        self.inputs = {
            i: 2 * len(design.latches) + i
            for i, node in enumerate(design.inputs) if live is None or node in live
        }
        self.values = {0: 0}
        self.values.update((design.latches[i], bdd.var(var)) for i, var in self.state.items())
        self.values.update((design.inputs[i], bdd.var(var)) for i, var in self.inputs.items())
        self.init = self.cube({i: design.resets[i] for i in self.state if design.resets[i] is not None})
        self.allowed = bdd.product(self.literal(x) for x in design.constraints)
        self.bad = bdd.both(self.allowed, self.literal(design.bad))

    def literal(self, lit):
        pending = [(lit // 2, False)]
        while pending:
            node, expanded = pending.pop()
            if node in self.values:
                continue
            left, right = self.design.gates[node]
            if expanded:
                self.values[node] = self.bdd.both(self.signed(left), self.signed(right))
            else:
                pending.extend(((node, True), (right // 2, False), (left // 2, False)))
        return self.signed(lit)

    def signed(self, literal):
        result = self.values[literal // 2]
        return self.bdd.negate(result) if literal & 1 else result

    def updates(self, root):
        needed = self.bdd.support(root)
        return {var: self.literal(self.design.updates[i]) for i, var in self.state.items() if var in needed}

    def cube(self, values):
        bdd = self.bdd
        return bdd.product(
            bdd.var(self.state[i]) if bit else bdd.negate(bdd.var(self.state[i]))
            for i, bit in values.items()
        )

    def state_model(self, model):
        return {i: int(model.get(var, False)) for i, var in self.state.items()}

    def input_model(self, model):
        return [int(model.get(self.inputs.get(i), False)) for i in range(len(self.design.inputs))]

    def counterexample(self, model, inputs):
        return {
            "initial": [
                int(model.get(i, False)) if bit is None else bit for i, bit in enumerate(self.design.resets)
            ],
            "inputs": inputs,
        }


def serialize(bdd, root):
    rows, index = [], {0: 0, 1: 1}

    def visit(node):
        if node not in index:
            var, low, high = bdd.nodes[node]
            require(var % 2 == 0, "non-state variable in invariant")
            pair = (visit(low), visit(high))
            index[node] = len(rows) + 2
            rows.append([var // 2, *pair])
        return index[node]

    result = visit(root)
    return {"root": result, "nodes": rows}


def validate(design, status, cert, cap):
    if status == "UNSAFE":
        state = tuple(cert["initial"])
        vectors = cert["inputs"]
        require(len(state) == len(design.latches) and all(x in (0, 1) for x in state), "invalid initial state")
        require(all(reset is None or reset == x for reset, x in zip(design.resets, state)), "initial reset violation")
        require(bool(vectors), "counterexample has no frames")
        for vector in vectors:
            require(len(vector) == len(design.inputs) and all(x in (0, 1) for x in vector), "invalid input vector")
            allowed, bad, state = design.step(state, vector)
            require(allowed, "counterexample violates an input constraint")
        require(bad, "last frame does not violate the property")
        return

    require(status == "SAFE", "no certificate for UNKNOWN")
    bdd = BDD(cap)
    original = Symbolic(design, bdd)
    table = [0, 1]
    for var, lo, hi in cert["nodes"]:
        require(type(var) is int and 0 <= var < len(design.latches), "invalid invariant variable")
        require(all(type(k) is int and 0 <= k < len(table) for k in (lo, hi)), "invalid invariant edge")
        table.append(bdd.ite(bdd.var(2 * var), table[hi], table[lo]))
    root = cert["root"]
    require(type(root) is int and 0 <= root < len(table), "invalid invariant root")
    invariant = table[root]
    require(not bdd.both(original.init, bdd.negate(invariant)), "invariant omits initial states")
    require(not bdd.both(invariant, original.bad), "invariant permits a bad state and input")
    primed = bdd.transform(invariant, original.updates(invariant))
    require(not bdd.product((invariant, original.allowed, bdd.negate(primed))), "invariant is not inductive")


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}), file=sys.stderr, flush=True)


def forward(system, abstract):
    bdd = system.bdd
    initial_hit = bdd.both(system.init, system.bad)
    if initial_hit:
        model = bdd.model(initial_hit)
        emit("frontier", depth=0, bdd_nodes=len(bdd.nodes))
        return "UNSAFE", system.counterexample(system.state_model(model), [system.input_model(model)])
    if abstract:
        constants = {i: system.design.resets[i] for i in system.state if system.design.resets[i] is not None}
        while True:
            invariant = system.cube(constants)
            if bdd.both(invariant, system.bad):
                emit("abstraction_failed", remaining=len(constants), bdd_nodes=len(bdd.nodes))
                break
            allowed = bdd.both(invariant, system.allowed)
            retained = {
                i: bit for i, bit in constants.items()
                if not bdd.both(allowed, bdd.negate(system.literal(system.design.updates[i]))
                                if bit else system.literal(system.design.updates[i]))
            }
            emit("abstraction", constants=len(constants), retained=len(retained), bdd_nodes=len(bdd.nodes))
            if retained == constants:
                return "SAFE", serialize(bdd, invariant)
            constants = retained

    frontier = reached = system.init
    layers = [frontier]
    partitions = [system.allowed]
    replacements = {}
    for i, var in system.state.items():
        update = system.literal(system.design.updates[i])
        next_var = bdd.var(var + 1)
        partitions.append(bdd.ite(next_var, update, bdd.negate(update)))
        replacements[var + 1] = bdd.var(var)

    last = {var: 0 for var in (*system.state.values(), *system.inputs.values())}
    for position, partition in enumerate(partitions, 1):
        for var in bdd.support(partition) & last.keys():
            last[var] = position
    eliminate = [set() for _ in range(len(partitions) + 1)]
    for var, position in last.items():
        eliminate[position].add(var)
    while True:
        emit("frontier", depth=len(layers) - 1, bdd_nodes=len(bdd.nodes))
        hit = bdd.both(frontier, system.bad)
        if hit:
            model = bdd.model(hit)
            inputs = [system.input_model(model)]
            target = system.state_model(model)
            for layer in reversed(layers[:-1]):
                desired = system.cube(target)
                preimage = bdd.transform(desired, system.updates(desired))
                predecessor = bdd.product((layer, system.allowed, preimage))
                model = bdd.model(predecessor)
                inputs.append(system.input_model(model))
                target = system.state_model(model)
            return "UNSAFE", system.counterexample(target, list(reversed(inputs)))
        image = bdd.transform(frontier, {}, eliminate[0])
        for position, partition in enumerate(partitions, 1):
            image = bdd.transform(bdd.both(image, partition), {}, eliminate[position])
        image = bdd.transform(image, replacements)
        frontier = bdd.both(image, bdd.negate(reached))
        if not frontier:
            return "SAFE", serialize(bdd, reached)
        reached = bdd.either(reached, frontier)
        layers.append(frontier)


def pdr(system):
    """Fixed IC3/PDR baseline with BDD-backed satisfiability queries."""
    bdd = system.bdd
    frames = [set(), set()]
    roots = [system.init, 1]

    def cube(literals):
        return system.cube(dict(literals))

    def predecessor(literals, level):
        state = cube(literals)
        return bdd.product((roots[level], system.allowed, bdd.transform(state, system.updates(state))))

    def block(state, level, tail):
        literals = tuple(state.items())
        if bdd.both(cube(literals), system.init):
            return system.counterexample(state, tail)
        require(level > 0, "invalid proof obligation")
        while True:
            previous = predecessor(literals, level - 1)
            if not previous:
                break
            model = bdd.model(previous)
            counterexample = block(system.state_model(model), level - 1, [system.input_model(model), *tail])
            if counterexample is not None:
                return counterexample
        generalized = literals
        for literal in literals:
            trial = tuple(item for item in generalized if item != literal)
            if not bdd.both(cube(trial), system.init) and not predecessor(trial, level - 1):
                generalized = trial
        clause = bdd.negate(cube(generalized))
        for frame in range(1, level + 1):
            frames[frame].add(generalized)
            roots[frame] = bdd.both(roots[frame], clause)
        return None

    while True:
        last = len(frames) - 1
        emit("pdr_frame", depth=last, clauses=len(frames[last]), bdd_nodes=len(bdd.nodes))
        while True:
            hit = bdd.both(roots[last], system.bad)
            if not hit:
                break
            model = bdd.model(hit)
            counterexample = block(system.state_model(model), last, [system.input_model(model)])
            if counterexample is not None:
                return "UNSAFE", counterexample
        frames.append(set())
        roots.append(1)
        for level in range(1, last + 1):
            for literals in sorted(frames[level] - frames[level + 1]):
                if not predecessor(literals, level):
                    frames[level + 1].add(literals)
                    roots[level + 1] = bdd.both(roots[level + 1], bdd.negate(cube(literals)))
            if roots[level] == roots[level + 1]:
                return "SAFE", serialize(bdd, roots[level])


def abc_certificate(directory, design, cap):
    invariant_path = directory / "invariant.pla"
    trace_path = directory / "trace.cex"
    # ABC can dump the last frame even when it finds a counterexample.
    if trace_path.exists():
        lines = trace_path.read_text(encoding="ascii").splitlines()
        require(lines and lines[-1] == "# DONE", "incomplete ABC trace")
        require(all(set(line) <= {"0", "1"} for line in lines[:-1]), "nonconcrete ABC trace")
        return "UNSAFE", {"initial": list(map(int, lines[0])),
                          "inputs": [list(map(int, line)) for line in lines[1:-1]]}
    if invariant_path.exists():
        bdd = BDD(cap)
        system = Symbolic(design, bdd)
        clauses = []
        columns = None
        for line in invariant_path.read_text(encoding="ascii").splitlines():
            fields = line.split()
            if not fields or fields[0].startswith("#"):
                continue
            if fields[0] == ".ilb":
                require(all(name.startswith("lo") and name[2:].isdigit() for name in fields[1:]),
                        "unexpected ABC latch names")
                columns = [int(name[2:]) for name in fields[1:]]
                require(len(set(columns)) == len(columns) and all(i in system.state for i in columns),
                        "invalid ABC latch mapping")
            elif not fields[0].startswith("."):
                require(columns is not None and len(fields) == 2 and fields[1] == "1",
                        "unexpected ABC PLA row")
                row = fields[0]
                require(len(row) == len(columns) and set(row) <= {"0", "1", "-"}, "invalid ABC PLA cube")
                clause = {i: int(bit) for i, bit in zip(columns, row) if bit != "-"}
                clauses.append(bdd.negate(system.cube(clause)))
        return "SAFE", serialize(bdd, bdd.product(clauses))
    raise Budget("ABC produced no certificate")


def run_worker(args, abc_directory=None):
    try:
        data = Path(args.design).read_bytes()
        design = read_design(data, args.property, args.kind)
        digest = hashlib.sha256(data).hexdigest()
        if args.check:
            result = json.loads(Path(args.check).read_text(encoding="utf-8"))
            require(result["design_sha256"] == digest, "certificate design hash mismatch")
            require(result["property"] == args.property and result["kind"] == args.kind, "certificate property mismatch")
            validate(design, result["status"], result["certificate"], args.node_limit)
            return {"status": "VALID", "certified": result["status"]}
        if abc_directory is not None:
            header = data.split(b"\n", 1)[0].split()
            require(header[0] == b"aig" and len(header) == 6 and header[4] == b"1"
                    and args.property == 0 and args.kind != "bad" and not any(design.resets),
                    "ABC adapter requires one legacy binary output and zero resets")
            status, cert = abc_certificate(abc_directory, design, args.node_limit)
            validate(design, status, cert, args.node_limit)
            return {"status": status, "certificate": cert, "design_sha256": digest,
                    "property": args.property, "kind": args.kind}
        live = design.cone() if args.engine == "candidate" else None
        emit("design", latches=len(design.latches), inputs=len(design.inputs),
             live_latches=sum(live is None or node in live for node in design.latches))
        bdd = BDD(args.node_limit)
        system = Symbolic(design, bdd, live)
        if args.engine == "pdr":
            status, cert = pdr(system)
        else:
            status, cert = forward(system, args.engine == "candidate")
        validate(design, status, cert, args.node_limit)
        return {"status": status, "certificate": cert, "design_sha256": digest,
                "property": args.property, "kind": args.kind}
    except (Budget, MemoryError, RecursionError, OSError, ValueError, KeyError, TypeError) as exc:
        return {"status": "UNKNOWN", "reason": f"{type(exc).__name__}: {exc}"}


def supervise(args):
    import resource
    import tempfile

    started = ENTRY_TIME
    deadline = started + args.seconds
    peak = 0

    def phase(action):
        nonlocal peak
        if time.monotonic() >= deadline:
            return True, 0
        pid = os.fork()
        if pid == 0:
            try:
                limit = int(args.memory_mib * 1024 * 1024)
                resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
                action()
            finally:
                os._exit(0)
        timed_out = False
        while True:
            child, status, usage = os.wait4(pid, os.WNOHANG)
            if child:
                timed_out = time.monotonic() > deadline
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                _, status, usage = os.wait4(pid, 0)
                break
            time.sleep(min(0.001, remaining))
        peak = max(peak, usage.ru_maxrss)
        return timed_out, status

    with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryFile() as result:
        directory = Path(scratch) if args.engine == "abc" and not args.check else None
        timed_out = False
        status = 0
        if directory is not None:
            source = Path(args.design).absolute()

            def run_abc():
                try:
                    os.chdir(directory)
                    Path("design.aig").symlink_to(source)
                    os.dup2(2, 1)
                    os.execl(args.abc, args.abc, "-c",
                             "read_aiger design.aig; pdr -d -e -I invariant.pla; write_cex -a trace.cex")
                except OSError as exc:
                    emit("abc_launch_failed", reason=str(exc))
                    os._exit(1)

            timed_out, status = phase(run_abc)

        def solve_and_check():
            report = run_worker(args, directory)
            result.write(json.dumps(report, separators=(",", ":")).encode())
            result.flush()

        if not timed_out and status == 0:
            timed_out, status = phase(solve_and_check)
        if timed_out:
            report = {"status": "UNKNOWN", "reason": "wall timeout"}
        else:
            result.seek(0)
            try:
                report = json.load(result)
            except (ValueError, OSError):
                report = {"status": "UNKNOWN", "reason": f"worker exited without result (wait status {status})"}
    return {**report, "wall_seconds": time.monotonic() - started, "peak_rss_kib": peak,
            "memory_limit_mib": args.memory_mib, "time_limit_seconds": args.seconds}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design")
    parser.add_argument("--property", type=int, default=0)
    parser.add_argument("--kind", choices=("auto", "bad", "output"), default="auto")
    parser.add_argument("--engine", choices=("candidate", "reach", "pdr", "abc"), default="candidate")
    parser.add_argument("--abc", default="/usr/bin/yosys-abc")
    parser.add_argument("--check", metavar="RESULT_JSON")
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--memory-mib", type=int, default=128)
    parser.add_argument("--node-limit", type=int, default=250_000)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("run this verifier on Linux for RLIMIT_AS and wait4 accounting")
    if not (0 < args.seconds < float("inf") and args.memory_mib > 0 and args.node_limit >= 2):
        parser.error("limits must be finite and positive, with at least two BDD nodes")
    result = supervise(args)
    print(json.dumps(result, separators=(",", ":")))
    if args.check and result["status"] != "VALID":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
