"""Reproducible RTL generation, mapping, and full-domain equivalence for 32-of-12."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time


WIDTH, THRESHOLD = 32, 12
STAGE_SECONDS = 40
BDD_LIMIT = 500_000
ABC_SCRIPT = (
    "strash; ifraig; scorr; dc2; dretime; strash; &get -n; &dch -f; "
    "&nf; &put; buffer; upsize; dnsize; stime -p"
)


class RTL:
    def __init__(self):
        self.lines = ["module threshold32(input wire [31:0] x, output wire y);"]

    def wire(self, expr, width=1):
        name = f"n{len(self.lines)}"
        bus = f"[{width - 1}:0] " if width > 1 else ""
        self.lines.append(f"  wire {bus}{name} = {expr};")
        return name

    def finish(self, result):
        return "\n".join([*self.lines, f"  assign y = {result};", "endmodule", ""])


def count(rtl, bits):
    if len(bits) == 1:
        return bits[0]
    split = len(bits) // 2
    a = count(rtl, bits[:split])
    b = count(rtl, bits[split:])
    return rtl.wire(f"{a} + {b}", len(bits).bit_length())


def compressor(rtl, a, b, c=None, majority=False):
    p = rtl.wire(f"{a} ^ {b}")
    if c is None:
        return p, rtl.wire(f"{a} & {b}")
    if majority:
        carry = rtl.wire(f"({a} & {b}) | ({a} & {c}) | ({b} & {c})")
    else:
        carry = rtl.wire(f"({a} & {b}) | ({p} & {c})")
    return rtl.wire(f"{p} ^ {c}"), carry


def vector(bits):
    return "{" + ", ".join(reversed(bits)) + "}"


def reduce_columns(rtl, bits, target, schedule, landing, majority=False, blocks=None):
    direct = landing == "direct12"
    if direct and target != 12:
        raise ValueError("direct comparator requires threshold 12")
    # With the offset method, bit 5 gives the carry across 32.
    offset = 0 if direct else 32 - target
    columns = [[], [], [], [], [], []]
    if blocks:
        for i in range(0, len(bits), blocks):
            group = bits[i:i+blocks]
            subtotal = count(rtl, group)
            for bit in range(len(group).bit_length()):
                columns[bit].append(subtotal if len(group) == 1 else f"{subtotal}[{bit}]")
    else:
        columns[0] = list(bits)
    for i in range(5):
        if offset & (1 << i):
            columns[i].append("1'b1")

    def lower():
        result = []
        for column in columns:
            result.append(column[0] if column else "1'b0")
        return result

    if schedule.startswith("wallace"):
        while max(map(len, columns)) > 2:
            following = [[] for _ in columns]
            for i, column in enumerate(columns):
                while len(column) > 2:
                    if schedule == "wallace_reverse":
                        picks, column = column[-3:], column[:-3]
                    elif schedule == "wallace_edges":
                        picks, column = [column[0], *column[-2:]], column[1:-2]
                    else:
                        picks, column = column[:3], column[3:]
                    s, c = compressor(rtl, *picks, majority=majority)
                    following[i].append(s)
                    if i + 1 < len(columns):
                        following[i + 1].append(c)
                following[i].extend(column)
            columns = following
    elif schedule in ("dadda", "dadda_reverse", "dadda_trim"):
        for height in (28, 19, 13, 9, 6, 4, 3, 2):
            for i, column in enumerate(columns):
                while len(column) > height:
                    tail = schedule == "dadda_reverse"
                    take = 2 if len(column) == height + 1 and schedule != "dadda_trim" else 3
                    picks = column[-take:] if tail else column[:take]
                    if tail:
                        del column[-take:]
                    else:
                        del column[:take]
                    s, c = compressor(rtl, *picks, majority=majority)
                    column.insert(0, s) if tail else column.append(s)
                    if i + 1 < len(columns):
                        columns[i + 1].append(c)
    else:
        raise ValueError(schedule)
    a = lower()
    b = [column[1] if len(column) == 2 else "1'b0" for column in columns]
    if direct:
        # The bottom two weights matter only through their carry into weight 4.
        c4 = rtl.wire(f"({a[1]} & {b[1]}) | (({a[1]} | {b[1]}) & {a[0]} & {b[0]})")
        wide = rtl.wire(" | ".join((*a[4:], *b[4:])))
        return (f"{wide} | ({a[3]} & {b[3]}) | "
                f"(({a[3]} | {b[3]}) & ({a[2]} | {b[2]} | {c4})) | "
                f"({a[2]} & {b[2]} & {c4})")
    if landing == "add":
        out = rtl.wire(f"{vector(a)} + {vector(b)}", 6)
        return f"{out}[5]"
    if landing in ("parallel_carry", "parallel_or", "grouped_or"):
        g = [rtl.wire(f"{x} & {y}") for x, y in zip(a[:5], b[:5])]
        p = [rtl.wire(f"{x} | {y}") for x, y in zip(a[:5], b[:5])]
        if landing == "grouped_or":
            lower = rtl.wire(f"{g[1]} | ({p[1]} & {g[0]})")
            p, g = p[2:], g[2:]
            terms = ["(" + " & ".join([lower, *p]) + ")"]
        else:
            terms = []
        terms.extend("(" + " & ".join([item, *p[i + 1:]]) + ")" for i, item in enumerate(g))
        carry = rtl.wire(" | ".join(terms))
    else:
        carry = "1'b0"
        for x, y in zip(a[:5], b[:5]):
            carry = rtl.wire(f"({x} & {y}) | (({x} | {y}) & {carry})")
    operator = " | " if landing.endswith("_or") else " ^ "
    # Before truncation, the total is at most 63. The bit-5 operands and
    # carry cannot have two asserted signals together, so OR is sound here.
    return operator.join((a[5], b[5], carry))


def csa_exact(rtl, bits):
    # The exact count uses a 6-bit result. With target 32 the offset is zero.
    columns = [list(bits), [], [], [], [], []]
    while max(map(len, columns)) > 2:
        following = [[] for _ in columns]
        for i, column in enumerate(columns):
            while len(column) > 2:
                s, c = compressor(rtl, *column[:3])
                column = column[3:]
                following[i].append(s)
                if i + 1 < len(columns):
                    following[i + 1].append(c)
            following[i].extend(column)
        columns = following
    a = [column[0] if column else "1'b0" for column in columns]
    b = [column[1] if len(column) == 2 else "1'b0" for column in columns]
    value = rtl.wire(f"{vector(a)} + {vector(b)}", 6)
    return f"{value} >= 6'd12"


def rank_merge(rtl, left, right, maximum):
    def term(i, j):
        if i == 0:
            return right[j - 1]
        if j == 0:
            return left[i - 1]
        return f"({left[i - 1]} & {right[j - 1]})"

    return [
        rtl.wire(" | ".join(term(i, k-i) for i in range(max(0, k-len(right)), min(k, len(left))+1)))
        for k in range(1, min(maximum, len(left) + len(right)) + 1)
    ]


def ranks(rtl, bits, maximum, leaf):
    if len(bits) <= leaf:
        result = count(rtl, bits)
        return [
            result if len(bits) == 1 else rtl.wire(f"{result} >= {k}")
            for k in range(1, min(len(bits), maximum) + 1)
        ]
    half = len(bits) // 2
    return rank_merge(rtl, ranks(rtl, bits[:half], maximum, leaf),
                      ranks(rtl, bits[half:], maximum, leaf), maximum)


def threshold_split(rtl, bits, cut, threshold, style):
    left, right = bits[:cut], bits[cut:]
    if style == "count":
        u, v = count(rtl, left), count(rtl, right)
        left_ranks = [rtl.wire(f"{u} >= {k}") for k in range(1, min(cut, threshold) + 1)]
        right_ranks = [rtl.wire(f"{v} >= {k}") for k in range(1, min(len(right), threshold) + 1)]
    elif style == "mix":
        u = count(rtl, left)
        left_ranks = [rtl.wire(f"{u} >= {k}") for k in range(1, min(cut, threshold) + 1)]
        right_ranks = ranks(rtl, right, threshold, 2)
    else:
        left_ranks = ranks(rtl, left, threshold, 2)
        v = count(rtl, right)
        right_ranks = [rtl.wire(f"{v} >= {k}") for k in range(1, min(len(right), threshold) + 1)]
    return rank_merge(rtl, left_ranks, right_ranks, threshold)[threshold-1]


def sorting(rtl, bits, algorithm):
    def swap(left, right, descending=True):
        a, b = bits[left], bits[right]
        lo, hi = rtl.wire(f"{a} & {b}"), rtl.wire(f"{a} | {b}")
        bits[left], bits[right] = (hi, lo) if descending else (lo, hi)

    def odd_merge(lo, length, gap):
        if 2*gap >= length:
            swap(lo, lo+gap)
            return
        odd_merge(lo, length, 2*gap)
        odd_merge(lo+gap, length, 2*gap)
        for i in range(lo+gap, lo+length-gap, 2*gap):
            swap(i, i+gap)

    def odd_sort(lo, length):
        if length > 1:
            half = length // 2
            odd_sort(lo, half)
            odd_sort(lo+half, half)
            odd_merge(lo, length, 1)

    if algorithm == "odd_even":
        odd_sort(0, len(bits))
    else:
        stage = 2
        while stage <= len(bits):
            stride = stage // 2
            while stride:
                for i in range(len(bits)):
                    other = i ^ stride
                    if i < other:
                        swap(i, other, (i & stage) == 0)
                stride //= 2
            stage *= 2
    return bits


def design(name):
    rtl = RTL()
    x = [f"x[{i}]" for i in range(WIDTH)]
    part = name.split(".")
    family = part[0]
    if name in ("baseline", "negative_control"):
        result = f"{count(rtl, x)} >= 6'd{THRESHOLD + (name == 'negative_control')}"
    elif family == "exact_csa":
        result = csa_exact(rtl, x)
    elif family == "carry":
        dual = "dual" in part
        x = [f"~{bit}" for bit in x] if dual else x
        k = WIDTH - THRESHOLD + 1 if dual else THRESHOLD
        block = next((int(p[1:]) for p in part[3:] if re.fullmatch(r"b\d+", p)), None)
        result = reduce_columns(rtl, x, k, part[1], part[2], "majority" in part, block)
        if dual:
            result = f"~({result})"
    elif family == "rank":
        result = ranks(rtl, x, THRESHOLD, int(part[1]))[-1]
    elif family == "split":
        result = threshold_split(rtl, x, int(part[1]), THRESHOLD, part[2])
    elif family == "sort":
        if len(part) == 2:
            result = sorting(rtl, x, part[1])[THRESHOLD - 1]
        else:
            block = int(part[2])
            groups = [sorting(rtl, x[i:i+block], part[1]) for i in range(0, WIDTH, block)]
            while len(groups) > 1:
                groups = [rank_merge(rtl, left, right, THRESHOLD)
                          for left, right in zip(groups[::2], groups[1::2])]
            result = groups[0][THRESHOLD - 1]
    else:
        raise ValueError(name)
    return rtl.finish(result)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_command(command, folder, log):
    with (folder / log).open("w") as output:
        proc = subprocess.Popen(command, cwd=folder, stdout=output, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            code = proc.wait(timeout=STAGE_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise ValueError(f"{log} timed out ({STAGE_SECONDS}s)") from None
        if code != 0:
            raise ValueError(f"{log} exited with code {code}")


def compare(aag, order="natural"):
    """Canonical ROBDD comparison of a 32-input AAG to the threshold recurrence."""
    rows = aag.read_text().splitlines()
    tag, _, ni, nl, no, ng = rows[0].split()
    if (tag, int(ni), int(nl), int(no)) != ("aag", WIDTH, 0, 1):
        raise ValueError("unexpected proof interface")
    gates = int(ng)
    input_literals = list(map(int, rows[1:1+WIDTH]))
    output_literal = int(rows[1+WIDTH])
    rank = {}
    output_name = None
    for row in rows[2+WIDTH+gates:]:
        if row == "c":
            break
        match = re.fullmatch(r"i(\d+) x\[(\d+)\]", row)
        if match:
            rank[int(match[1])] = int(match[2])
        elif row.startswith("o0 "):
            output_name = row[3:]
    if set(rank) != set(range(WIDTH)) or set(rank.values()) != set(range(WIDTH)) or output_name != "y":
        raise ValueError("literal-to-port mapping is incomplete")
    variable_order = list(range(WIDTH))
    if order == "edges":
        edge = variable_order
        variable_order = []
        while edge:
            variable_order.extend([edge[0], *reversed(edge[-2:])] if len(edge) >= 3 else edge)
            edge = edge[1:-2]
    elif order != "natural":
        raise ValueError("unknown BDD variable ordering")
    rank_by_input = {bit: position for position, bit in enumerate(variable_order)}
    # The low bit is a complemented edge. Canonicalize regular nodes to have an even low edge.
    table, unique = [None], {}

    def node(var, low, high):
        if low == high:
            return low
        inv = low & 1
        key = (var, low ^ inv, high ^ inv)
        regular = unique.get(key)
        if regular is None:
            if len(table) >= BDD_LIMIT:
                raise ValueError(f"BDD node limit ({BDD_LIMIT})")
            regular = len(table) << 1
            unique[key] = regular
            table.append(key)
        return regular ^ inv

    @lru_cache(maxsize=2*BDD_LIMIT)
    def intersect(a, b):
        if a > b:
            return intersect(b, a)
        if a == 0 or a == b ^ 1:
            return 0
        if a == 1 or a == b:
            return b
        var = min(table[a >> 1][0], table[b >> 1][0])

        def split(ref):
            index, lo, hi = table[ref >> 1]
            return (lo ^ (ref & 1), hi ^ (ref & 1)) if index == var else (ref, ref)

        al, ah = split(a)
        bl, bh = split(b)
        return node(var, intersect(al, bl), intersect(ah, bh))

    @lru_cache(maxsize=None)
    def spec(var, needed):
        if needed <= 0:
            return 1
        if WIDTH - var < needed:
            return 0
        return node(var, spec(var + 1, needed), spec(var + 1, needed - 1))

    bdd_lit = {0: 0}
    for i, wire in enumerate(input_literals):
        bdd_lit[wire] = node(rank_by_input[rank[i]], 0, 1)
    for row in rows[2+WIDTH:2+WIDTH+gates]:
        dest, left, right = map(int, row.split())
        bdd_lit[dest] = intersect(bdd_lit[left & ~1] ^ (left & 1), bdd_lit[right & ~1] ^ (right & 1))
    got = bdd_lit[output_literal & ~1] ^ (output_literal & 1)
    expected = spec(0, THRESHOLD)
    result = {"valid": got == expected, "aig_gates": gates, "bdd_nodes_allocated": len(table) - 1,
              "aag_sha256": sha(aag), "variable_order": order}
    if got != expected:
        different = intersect(got, expected ^ 1) ^ 1
        different = intersect(different, intersect(got ^ 1, expected) ^ 1) ^ 1
        value = 0
        while different > 1:
            var, lo, hi = table[different >> 1]
            lo ^= different & 1
            hi ^= different & 1
            if lo:
                different = lo
            else:
                value |= 1 << variable_order[var]
                different = hi
        result["counterexample"] = f"{value:08x}"
        result["popcount"] = value.bit_count()
    return result


def evaluate(args, name):
    folder = args.run / name
    folder.mkdir()
    beginning = time.monotonic()
    data = {"name": name}
    stage = "generation"
    try:
        (folder / "candidate.v").write_text(design(name))
        (folder / "abc.script").write_text(ABC_SCRIPT + "\n")
        (folder / "timing.constr").write_text("set_driving_cell BUF_X1\nset_load 5.0\n")
        # Generated symlink avoids quoting differences in ABC's script parser.
        (folder / "cells.lib").symlink_to(args.library)
        steps = {
            "synth": "read_verilog candidate.v; synth -top threshold32 -noabc; "
                     "abc -liberty cells.lib -constr timing.constr -script abc.script; "
                     "stat -liberty cells.lib; write_verilog -noattr mapped.v",
            "rtl_proof": "read_verilog candidate.v; hierarchy -check -top threshold32; "
                         "proc; flatten; techmap; opt; aigmap; clean; write_aiger -ascii -symbols rtl.aag",
            "mapped_proof": "read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch cells.lib; "
                            "read_verilog mapped.v; hierarchy -check -top threshold32; "
                            "flatten; proc; techmap; opt; aigmap; clean; write_aiger -ascii -symbols mapped.aag",
        }
        for stage, script in steps.items():
            (folder / f"{stage}.ys").write_text(script + "\n")
            started = time.monotonic()
            run_command([args.yosys, "-Q", "-T", "-s", f"{stage}.ys"], folder, f"{stage}.log")
            if stage == "synth":
                log = (folder / "synth.log").read_text()
                area = re.search(r"Chip area for module.*?:\s*([\d.]+)", log)
                delay = re.search(r"Delay\s*=\s*([\d.]+)\s*ps", log)
                if not area or not delay:
                    raise ValueError("could not read area or delay")
                data.update(area_um2=float(area[1]), delay_ps=float(delay[1]),
                            rtl_sha256=sha(folder / "candidate.v"), mapped_sha256=sha(folder / "mapped.v"))
            else:
                aag = "rtl.aag" if stage == "rtl_proof" else "mapped.aag"
                data[stage] = compare(folder / aag)
                if not data[stage]["valid"]:
                    raise ValueError(f"formal mismatch at x=0x{data[stage]['counterexample']}")
            data[f"{stage}_seconds"] = time.monotonic() - started
        data["status"] = "verified"
    except (ValueError, OSError, RecursionError, MemoryError) as exc:
        data.update(status="failed", stage=stage, error=str(exc))
    data["wall_seconds"] = time.monotonic() - beginning
    (folder / "result.json").write_text(json.dumps(data, indent=2) + "\n")
    return data


FIRST = (
    "baseline", "negative_control", "exact_csa",
    "carry.wallace.add", "carry.wallace.parallel_carry", "carry.dadda.add",
    "carry.dadda.parallel_carry", "carry.dadda.ripple", "carry.wallace.add.dual",
    "rank.1", "rank.4", "rank.8",
    "split.8.count", "split.16.count", "split.16.mix", "sort.odd_even", "sort.bitonic",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--library", type=Path, default=Path("nangate45.lib"))
    parser.add_argument("--yosys", default="/usr/bin/yosys")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--names", nargs="+", default=FIRST)
    args = parser.parse_args()
    args.library = args.library.resolve(strict=True)
    args.run.mkdir()
    meta = {"library_sha256": sha(args.library), "yosys": args.yosys, "abc_script": ABC_SCRIPT,
            "driver": "BUF_X1", "load_ff": 5.0, "per_tool_stage_seconds": STAGE_SECONDS,
            "bdd_node_limit": BDD_LIMIT, "variants": list(args.names)}
    (args.run / "environment.json").write_text(json.dumps(meta, indent=2) + "\n")
    with ThreadPoolExecutor(max_workers=args.jobs) as pool, (args.run / "results.jsonl").open("w") as log:
        for result in pool.map(lambda name: evaluate(args, name), args.names):
            line = json.dumps(result)
            print(line, flush=True)
            log.write(line + "\n")
            log.flush()


if __name__ == "__main__":
    main()
