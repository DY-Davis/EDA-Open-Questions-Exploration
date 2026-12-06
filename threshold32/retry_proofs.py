"""Repeat node-limited formal checks with a circuit-aligned variable order."""

import json
from pathlib import Path
import shutil
import time

from explore import compare, run_command, sha


def main():
    destination = Path("proof-retries")
    destination.mkdir()
    with (destination / "results.jsonl").open("w") as results:
        for run, name in (("round2", "carry.wallace_edges.parallel_or"),
                          ("round3", "carry.wallace_edges.direct12")):
            before = Path(run, name)
            folder = destination / name
            folder.mkdir()
            for file in ("mapped.v", "rtl.aag", "result.json"):
                shutil.copyfile(before / file, folder / ("original.json" if file == "result.json" else file))
            folder.joinpath("cells.lib").symlink_to(Path("nangate45.lib").resolve(strict=True))
            entry = json.loads((folder / "original.json").read_text())
            assert entry["mapped_sha256"] == sha(folder / "mapped.v")
            started = time.monotonic()
            current = {"name": name, "original_run": run, "status": "verified"}
            try:
                current["rtl_proof"] = compare(folder / "rtl.aag", "edges")
                script = (
                    "read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch cells.lib; "
                    "read_verilog mapped.v; hierarchy -check -top threshold32; "
                    "flatten; proc; techmap; opt; aigmap; clean; write_aiger -ascii -symbols mapped.aag"
                )
                (folder / "mapped_proof.ys").write_text(script + "\n")
                run_command(["/usr/bin/yosys", "-Q", "-T", "-s", "mapped_proof.ys"], folder, "mapped_proof.log")
                current["mapped_proof"] = compare(folder / "mapped.aag", "edges")
                if not all(current[key]["valid"] for key in ("rtl_proof", "mapped_proof")):
                    raise ValueError("formal mismatch")
            except (ValueError, MemoryError, OSError, RecursionError) as exc:
                current.update(status="failed", error=str(exc))
            current["wall_seconds"] = time.monotonic() - started
            text = json.dumps(current)
            (folder / "result.json").write_text(json.dumps(current, indent=2) + "\n")
            results.write(text + "\n")
            print(text, flush=True)


if __name__ == "__main__":
    main()
