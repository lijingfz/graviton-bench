#!/usr/bin/env python3
"""Pick and lock the main method for the fitted items (GEMM, 7-Zip) from one m7g.large run.

usage: tools/pick_main.py <results/m7g.large/<run-id>>

For each candidate variant the distance to the reference screenshot is the mean of
|ln(ours / reference)| over its single-core and all-vCPU cells. The closest one wins.
Refuses to run when config/main-method.json is already locked.
"""

import json
import math
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report  # noqa: E402

CONFIG = report.ROOT / "config/main-method.json"


def distance(run, metrics, var):
    nproc = int(run["env"]["nproc"])
    terms = []
    for metric in metrics:
        for t, key in ((1, "t1"), (nproc, "tall")):
            v = report.med(run, metric, var, t)
            if v is None:
                return math.inf
            terms.append(abs(math.log(v / report.REFERENCE[metric][key])))
    return statistics.mean(terms)


def main(argv):
    cfg = json.loads(CONFIG.read_text())
    if cfg.get("locked"):
        print("config/main-method.json is already locked; not changing it", file=sys.stderr)
        return 1
    run = report.load_run(argv[1])
    if run["env"]["instance_type"] != report.REFERENCE["instance_type"]:
        print("fit only on the reference instance type", file=sys.stderr)
        return 1
    table = {}
    for key, metrics in (("gemm", ("gemm-fp32", "gemm-fp64")), ("7zip", ("7zip",))):
        dists = {v: distance(run, metrics, v) for v in report.variants(run, metrics[0])}
        table[key] = {v: round(d, 4) for v, d in sorted(dists.items())}
        cfg["fit"][key] = min(dists, key=dists.get)
    cfg["locked"] = True
    cfg["locked_from_run"] = Path(argv[1]).name
    cfg["fit_distances"] = table
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"fit": cfg["fit"], "fit_distances": table}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
