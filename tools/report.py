#!/usr/bin/env python3
"""Build report.md for one run from its raw logs, or SUMMARY.md for all runs.

usage:
  tools/report.py <results/<type>/<run-id>>     -> writes report.md in that directory
  tools/report.py --summary <results>           -> writes results/SUMMARY.md

Every number in the reports is parsed from results/**/raw/*.txt by this script.
Nothing is typed in by hand; rerun the script to reproduce a report exactly.
"""

import json
import math
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REFERENCE = json.loads((ROOT / "reference/screenshot-m7g.json").read_text())
METHOD = json.loads((ROOT / "config/main-method.json").read_text())
PRICES = json.loads((ROOT / "config/prices.json").read_text())

# Nominal clock (GHz) and FP64 FLOP per cycle per physical core, for the "% of peak" column.
PEAK = {"m7g": (2.6, 16), "m8g": (2.8, 16), "m7i": (3.2, 32)}
CPU_NAMES = {"Neoverse-V1": "Graviton3（Neoverse V1）", "Neoverse-V2": "Graviton4（Neoverse V2）"}

RAW_NAME = re.compile(r"^(?P<item>[^_]+)__(?P<var>.+)__t(?P<t>\d+)__r(?P<r>\d+)\.txt$")
FLOAT = r"([0-9]+(?:\.[0-9]+)?)"


def parse_file(item, text):
    """Return {metric: value} for one raw log."""
    if "# exit: 0" not in text:
        return {}
    if item == "sysbench":
        m = re.search(r"events per second:\s+" + FLOAT, text)
        return {"sysbench": float(m.group(1))} if m else {}
    if item.startswith("gemm-"):
        m = re.search(r"RESULT .*gflops=" + FLOAT, text)
        return {item: float(m.group(1))} if m else {}
    if item == "7zip":
        tot = [ln for ln in text.splitlines() if ln.startswith("Tot:")]
        return {"7zip": float(re.findall(r"\d+", tot[-1])[-1])} if tot else {}
    if item == "stream":
        out = {}
        for name in ("Copy", "Triad"):
            m = re.search(rf"^{name}:\s+" + FLOAT, text, re.M)
            if m:
                out[f"stream-{name.lower()}"] = float(m.group(1)) / 1000.0
        return out
    if item.startswith("lat-"):
        m = re.search(r"RESULT .* ns=" + FLOAT + r" anon_huge_kb=(-?\d+)", text)
        return {item: float(m.group(1)), item + "-hugekb": float(m.group(2))} if m else {}
    if item == "c2c":
        m = re.search(r"rtt_ns=" + FLOAT + r" oneway_ns=" + FLOAT, text)
        return {"c2c-rtt": float(m.group(1)), "c2c-oneway": float(m.group(2))} if m else {}
    return {}


def load_run(run_dir):
    run_dir = Path(run_dir)
    values = {}
    for f in sorted((run_dir / "raw").glob("*.txt"), key=lambda p: p.name):
        m = RAW_NAME.match(f.name)
        if not m:
            continue
        for metric, v in parse_file(m["item"], f.read_text(errors="replace")).items():
            values.setdefault((metric, m["var"], int(m["t"])), []).append((int(m["r"]), v))
    values = {k: [v for _, v in sorted(rs)] for k, rs in values.items()}
    env = {}
    for line in (run_dir / "env.txt").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    timing_path = run_dir / "timing.json"
    timing = json.loads(timing_path.read_text()) if timing_path.exists() else {}
    return {"dir": run_dir, "values": values, "env": env, "timing": timing}


def med(run, metric, var, t):
    vs = run["values"].get((metric, var, t))
    return statistics.median(vs) if vs else None


def spread(vs):
    m = statistics.median(vs)
    return (max(vs) - min(vs)) / m * 100 if m else 0.0


def variants(run, metric):
    return sorted({v for (m, v, _) in run["values"] if m == metric})


def main_variant(run, key, metric):
    chosen = METHOD["fit"].get(key) if key in METHOD["fit"] else METHOD["fixed"].get(key)
    found = variants(run, metric)
    if chosen in found:
        return chosen
    if key == "7zip" and chosen:
        same_bin = [v for v in found if v.split("-")[0] == chosen.split("-")[0]]
        if same_bin:
            return same_bin[0]
    return found[0] if found else None


def fmt(metric, v):
    if v is None:
        return "—"
    if metric == "sysbench":
        return f"{v:,.0f} 次/s"
    if metric.startswith("gemm"):
        return f"{v:.2f} GFLOPS"
    if metric == "7zip":
        return f"{v:,.0f} MIPS"
    if metric.startswith("stream"):
        return f"{v:.2f} GB/s"
    return f"{v:.2f} ns"


def fmt_speedup(metric, s):
    if s is None:
        return "—"
    return f"{s:.3f}×" if metric == "sysbench" else f"{s:.2f}×"


def family(itype):
    return itype.split(".")[0]


def is_smt(env):
    return env.get("threads_per_core", "1") not in ("1", "")


def kib(nbytes):
    n = int(nbytes)
    if n >= 1 << 30:
        return f"{n / (1 << 30):g} GiB"
    if n >= 1 << 20:
        return f"{n / (1 << 20):g} MiB"
    return f"{n / 1024:g} KiB"


def peak_gflops(itype, env, dtype, threads):
    if family(itype) not in PEAK:
        return None
    ghz, fp64 = PEAK[family(itype)]
    per_core = ghz * fp64 * (2 if dtype == "fp32" else 1)
    nproc = int(env.get("nproc", "1"))
    tpc = int(env.get("threads_per_core", "1") or 1)
    cores = 1 if threads == 1 else max(1, nproc // tpc)
    return per_core * cores


CPU_ROWS = [
    ("sysbench", "sysbench", "sysbench CPU"),
    ("gemm-fp32", "gemm", "FP32 矩阵乘法"),
    ("gemm-fp64", "gemm", "FP64 矩阵乘法"),
    ("7zip", "7zip", "7-Zip 综合评分"),
]


def mem_rows(env):
    return [
        ("stream-copy", "stream", f"STREAM Copy 全部 vCPU 带宽"),
        ("stream-triad", "stream", f"STREAM Triad 全部 vCPU 带宽"),
        ("lat-l1", "lat-l1", f"L1 访问延迟（{kib(env.get('l1_test_bytes', 0))}）"),
        ("lat-l2", "lat-l2", f"L2 访问延迟（{kib(env.get('l2_test_bytes', 0))}）"),
        ("lat-mem", "lat-mem", f"内存随机访问延迟（{kib(env.get('mem_test_bytes', 0))}）"),
        ("c2c-rtt", "c2c", "核间通信往返延迟（CPU0↔CPU1）"),
    ]


def main_cells(run):
    """{metric: dict(value, t1, tall, speedup, var, reps)} for the main tables."""
    env = run["env"]
    nproc = int(env["nproc"])
    cells = {}
    for metric, key, _ in CPU_ROWS:
        var = main_variant(run, key, metric)
        t1, tall = med(run, metric, var, 1), med(run, metric, var, nproc)
        cells[metric] = {
            "var": var,
            "t1": t1,
            "tall": tall,
            "speedup": tall / t1 if t1 and tall else None,
            "reps": {1: run["values"].get((metric, var, 1), []), nproc: run["values"].get((metric, var, nproc), [])},
        }
    for metric, key, _ in mem_rows(env):
        var = main_variant(run, key, metric)
        t = nproc if metric.startswith("stream") else (2 if metric.startswith("c2c") else 1)
        cells[metric] = {"var": var, "value": med(run, metric, var, t), "reps": {t: run["values"].get((metric, var, t), [])}}
    return cells


def cpu_label(env):
    return CPU_NAMES.get(env.get("cpu_model", ""), env.get("cpu_model", "?"))


def summary_sentence(run, cells):
    env = run["env"]
    nproc = int(env["nproc"])
    s = cells["sysbench"]["speedup"]
    eff = s / nproc * 100 if s else 0
    spreads = [spread(vs) for c in cells.values() for vs in c["reps"].values() if len(vs) > 1]
    worst = max(spreads) if spreads else 0
    who = f"{cpu_label(env)} 的 {nproc} 个 vCPU"
    if is_smt(env):
        who += f"（{nproc // int(env['threads_per_core'])} 个物理核的超线程）"
    stable = "运行稳定" if worst < 5 else "个别项目波动较大"
    return (
        f"测完了，{who}，sysbench 计算性能是单核的 {s:.2f} 倍，并行效率 {eff:.2f}%，"
        f"5 遍之间最大波动 {worst:.1f}%，{stable}。"
    )


def ref_pairs(cells, env):
    """[(label, ours, ref, metric)] for every cell that has a reference value."""
    out = []
    names = {m: lbl for m, _, lbl in CPU_ROWS}
    for metric, _, _ in CPU_ROWS:
        r = REFERENCE[metric]
        out.append((names[metric] + " 单核", cells[metric]["t1"], r["t1"], metric))
        out.append((names[metric] + " 全部 vCPU", cells[metric]["tall"], r["tall"], metric))
        out.append((names[metric] + " 加速比", cells[metric]["speedup"], r["speedup"], "speedup"))
    for metric, _, label in mem_rows(env):
        out.append((label, cells[metric]["value"], REFERENCE[metric], metric))
    return out


def same_type_runs(run):
    """Every run of the same instance type found under results/ (this one included), oldest first."""
    parent = run["dir"].parent
    dirs = sorted(d for d in parent.iterdir() if (d / "env.txt").is_file() and (d / "raw").is_dir())
    return [run if d == run["dir"] else load_run(d) for d in dirs]


def launches_text(run, metric, var, t, unit):
    """Medians of the same cell across every launch of this instance type, or a note that there is only one."""
    runs = same_type_runs(run)
    if len(runs) < 2:
        return "本仓库里这个机型只有这一次开机，看不出开机之间的差异。"
    meds = [(r["dir"].name.split("-")[0], med(r, metric, var, t)) for r in runs]
    vals = [v for _, v in meds if v]
    parts = "，".join(f"{name} {v:.2f}" for name, v in meds if v)
    return (
        f"同机型各次开机的中位数（{unit}）：{parts}；开机之间相差 {(max(vals) - min(vals)) / min(vals) * 100:.1f}%。"
    )


def reason(run, metric, ours, ref):
    """Reason text for a >10% gap. Evidence comes from control runs in the same run; anything else is marked 推测."""
    env = run["env"]
    nproc = int(env["nproc"])
    if metric.startswith("gemm"):
        vals = [med(run, metric, v, 1) for v in variants(run, metric)]
        vals = [v for v in vals if v]
        return (
            f"证据：同一台机器上不同库和矩阵大小的单核结果在 {min(vals):.2f}–{max(vals):.2f} GFLOPS 之间（附录 A），"
            "测法决定结果；客户的具体测法未知（推测）"
        )
    if metric == "7zip":
        vs = variants(run, "7zip")
        if len(vs) > 1:
            parts = ", ".join(f"{v} {med(run, '7zip', v, 1):,.0f}" for v in vs)
            return f"证据：不同 7-Zip 版本单核结果 {parts} MIPS（附录 A）；其余推测：宿主机不同"
        if "transitional" in env.get("pkg_p7zip-full", ""):
            return (
                f"证据：本机 p7zip-full 是过渡包（{env['pkg_p7zip-full']}），实际也是 7-Zip 23.01，同一系统上无法对照 16.02。"
                "推测：截图用的 7-Zip 版本或字典大小不同"
            )
        return "推测：7-Zip 版本或字典大小与截图不同；本机只有一个版本可对照"
    if metric == "speedup":
        return "推测：加速比随单核和全部 vCPU 两个值一起变；7-Zip 的超线性加速比和版本有关"
    if metric.startswith("stream"):
        vs = run["values"].get((metric, "default", nproc), [])
        comp = med(run, metric, "compliant", nproc)
        text = f"证据：同一台机器 5 遍在 {min(vs):.2f}–{max(vs):.2f} GB/s 之间（波动 {spread(vs):.1f}%）。"
        text += launches_text(run, metric, "default", nproc, "GB/s")
        if comp:
            text += f"合规数组（每个数组 ≥ 4 倍 L3）为 {comp:.2f} GB/s，说明数组不在缓存里。"
        return text + "推测：.large 和别人共享宿主机的内存带宽，每次开机分到的不同"
    if metric == "lat-mem":
        huge = med(run, "lat-mem", "2m", 1)
        return (
            f"证据：同一台机器上换 2 MiB 大页为 {huge:.2f} ns（附录 B），页大小影响大；客户的页设置未知（推测）"
            if huge
            else "推测：页大小和访问模式不同"
        )
    if metric == "c2c-rtt":
        vs = run["values"].get(("c2c-rtt", "cpu0-cpu1", 2), [])
        near = sum(1 for v in vs if abs(v - ref) / ref <= 0.05)
        text = (
            f"证据：同一台机器 5 遍在 {min(vs):.2f}–{max(vs):.2f} ns 之间（波动 {spread(vs):.1f}%），"
            f"其中 {near} 遍离截图不到 5%。"
        )
        text += launches_text(run, "c2c-rtt", "cpu0-cpu1", 2, "ns")
        return text + "推测：两个 vCPU 线程落在片上网格的哪两个核、线程怎么调度，每遍和每次开机都不同"
    return "推测：区域和宿主机批次不同"


def render_run(run):
    env, timing = run["env"], run["timing"]
    itype = env["instance_type"]
    nproc = int(env["nproc"])
    cells = main_cells(run)
    mem_gib = int(env["mem_total_kb"]) / (1 << 20)
    smt = is_smt(env)
    all_hdr = f"全部 vCPU（{nproc}）"
    L = []
    w = L.append
    w(f"# {itype} 基准测试报告")
    w("")
    w(f"运行编号 `{run['dir'].name}`。本报告由 `tools/report.py` 从 `raw/` 原始日志生成，没有手改任何数字。")
    w("")
    w("> 主测法是对着截图反推的，数字接近不证明客户就这么测（过程见附录 A）。")
    w(f"> 参考截图在 {REFERENCE['region_label']}，本次在 {env['region']}（{env['az']}）。")
    w("")
    w(f"**一句话总结**：{summary_sentence(run, cells)}")
    w("")
    w(
        f"测试机为 AWS {env['region']} `{itype}`，{nproc} vCPU {mem_gib:.1f} GiB（系统可见），"
        f"{env['cpu_model']} 架构（{env['arch']}）。以下为每项 5 轮实测的中位数。"
    )
    if smt:
        w("")
        w(
            f"注意：x86 的 {nproc} 个 vCPU 是 {nproc // int(env['threads_per_core'])} 个物理核的超线程，"
            f"所以“{all_hdr}”一列不是多个物理核，加速比不能和 Graviton 直接比；核间延迟测的是同一个核的两个超线程。"
        )
    w("")
    w("## 1. CPU 计算性能")
    w("")
    w(f"| 测试项目 | 单核 | {all_hdr} | 加速比 |")
    w("|---|---:|---:|---:|")
    for metric, _, label in CPU_ROWS:
        c = cells[metric]
        w(f"| {label} | {fmt(metric, c['t1'])} | {fmt(metric, c['tall'])} | {fmt_speedup(metric, c['speedup'])} |")
    w("")
    w("## 2. 内存性能")
    w("")
    w("| 测试项目 | 实测结果 |")
    w("|---|---:|")
    for metric, _, label in mem_rows(env):
        note = "（同核超线程，不可和 ARM 比）" if smt and metric == "c2c-rtt" else ""
        w(f"| {label}{note} | {fmt(metric, cells[metric]['value'])} |")
    w("")

    w("## 3. 与参考截图对比")
    w("")
    if itype == REFERENCE["instance_type"]:
        w("差异 = (本次 − 截图) ÷ 截图。绝对值超过 10% 的格子标 ⚠ 并写原因；原因写“证据”的有同机对照实验，写“推测”的没有。")
    else:
        w(f"参考截图是 {REFERENCE['instance_type']}，本机是 {itype}，这里是跨机型对照，不是复现。差异 = (本次 − 截图) ÷ 截图。")
    w("")
    w("| 项 | 本次 | 截图 | 差异 | 原因（超 10% 时） |")
    w("|---|---:|---:|---:|---|")
    for label, ours, ref, metric in ref_pairs(cells, env):
        if ours is None:
            w(f"| {label} | — | {ref} | — | 没有测到 |")
            continue
        d = (ours - ref) / ref * 100
        flag = "⚠ " if abs(d) > 10 else ""
        why = reason(run, metric, ours, ref) if abs(d) > 10 and itype == REFERENCE["instance_type"] else ""
        if metric == "speedup":
            ours_s, ref_s = f"{ours:.3f}×", f"{ref}×"
        else:
            ours_s, ref_s = fmt(metric, ours), fmt(metric, ref)
        w(f"| {label} | {ours_s} | {ref_s} | {flag}{d:+.1f}% | {why} |")
    w("")

    w("## 4. 测试环境")
    w("")
    w("| 项 | 值 |")
    w("|---|---|")
    keys = [
        ("区域 / 可用区", f"{env['region']} / {env['az']}"),
        ("AMI", env.get("ami_id")),
        ("系统 / 内核", f"{env.get('os')} / {env.get('kernel')}"),
        ("CPU", f"{env.get('cpu_model')}，每核 {env.get('threads_per_core')} 线程"),
        ("缓存（每个实例）", f"L1d {kib(env['l1d_bytes'])}，L2 {kib(env['l2_bytes'])}，L3 {kib(env['l3_bytes'])}"),
        ("延迟测试大小（自动识别）", f"L1 = L1d÷2 = {kib(env['l1_test_bytes'])}，L2 = L2÷2 = {kib(env['l2_test_bytes'])}，内存 {kib(env['mem_test_bytes'])}"),
        ("透明大页 THP", f"enabled: {env.get('thp_enabled')}；主测法强制 4K 页（MADV_NOHUGEPAGE）"),
        ("gcc", env.get("gcc")),
        ("sysbench", env.get("sysbench")),
        ("7-Zip 包", f"7zip {env.get('pkg_7zip', '—')}；p7zip-full {env.get('pkg_p7zip-full', '未装')}"),
        ("OpenBLAS（系统）", env.get("pkg_libopenblas0-pthread")),
        ("numpy", f"pip 轮子 {env.get('numpy_wheel')}；系统 {env.get('numpy_system')}"),
    ]
    for k, v in keys:
        w(f"| {k} | {v} |")
    w("")

    w("## 5. 主表每项 5 遍原始值")
    w("")
    w("波动 = (最大 − 最小) ÷ 中位数。")
    w("")
    w("| 项 | 变体 | 线程 | 5 遍 | 中位数 | 波动 |")
    w("|---|---|---:|---|---:|---:|")
    for metric, c in cells.items():
        for t, vs in c["reps"].items():
            if not vs:
                continue
            rs = " / ".join(f"{v:.2f}" if v < 1000 else f"{v:,.0f}" for v in vs)
            w(f"| {metric} | {c['var']} | {t} | {rs} | {fmt(metric, statistics.median(vs))} | {spread(vs):.1f}% |")
    w("")

    w("## 附录 A. 主测法怎么选的")
    w("")
    if METHOD.get("locked"):
        w(
            f"矩阵乘法和 7-Zip 的主测法，是在第一次 m7g.large 运行（`{METHOD.get('locked_from_run')}`）上，"
            "从下面这些变体里选出离截图最近的一个（`tools/pick_main.py`，按各格子 |ln(本次÷截图)| 的平均值），"
            f"然后写进 `config/main-method.json` 锁定：矩阵乘法 `{METHOD['fit']['gemm']}`，7-Zip `{METHOD['fit']['7zip']}`。"
            "锁定后没有再为接近截图改任何参数。其他项目的测法在第一次运行前就定好了，没有拟合。"
        )
    else:
        w("主测法尚未锁定：下表是候选变体。")
    w("")
    w("矩阵乘法：numpy `matmul`，先不计时跑一次，再计时一次；GFLOPS = 2·N³ ÷ 秒。单核用 `OPENBLAS_NUM_THREADS=1`。")
    w("“wheel” = pip 装的 numpy 轮子自带的 OpenBLAS；“system” = Ubuntu 的 python3-numpy + libopenblas0-pthread。")
    w("")
    w(f"| 变体 | FP32 单核 | FP32 {all_hdr} | FP64 单核 | FP64 {all_hdr} | FP64 单核占峰值 | 与截图距离 |")
    w("|---|---:|---:|---:|---:|---:|---:|")
    for var in variants(run, "gemm-fp64"):
        vals = [med(run, d, var, t) for d in ("gemm-fp32", "gemm-fp64") for t in (1, nproc)]
        refs = [REFERENCE[d][k] for d in ("gemm-fp32", "gemm-fp64") for k in ("t1", "tall")]
        peak = peak_gflops(itype, env, "fp64", 1)
        pct = f"{vals[2] / peak * 100:.0f}%" if peak and vals[2] else "—"
        dist = statistics.mean(abs(math.log(v / r)) for v, r in zip(vals, refs) if v)
        mark = " ← 主测法" if var == cells["gemm-fp64"]["var"] else ""
        w(f"| {var}{mark} | " + " | ".join(f"{v:.2f}" if v else "—" for v in vals) + f" | {pct} | {dist:.3f} |")
    w("")
    if family(itype) in PEAK:
        ghz, f64 = PEAK[family(itype)]
        w(f"峰值按 {ghz} GHz × {f64} FP64 FLOP/周期/核估算（FP32 加倍）；只作参考。")
        w("")
    w(f"| 7-Zip 变体 | 单核 | {all_hdr} | 加速比 | 与截图距离 |")
    w("|---|---:|---:|---:|---:|")
    for var in variants(run, "7zip"):
        a, b = med(run, "7zip", var, 1), med(run, "7zip", var, nproc)
        dist = statistics.mean([abs(math.log(a / REFERENCE["7zip"]["t1"])), abs(math.log(b / REFERENCE["7zip"]["tall"]))]) if a and b else float("nan")
        mark = " ← 主测法" if var == cells["7zip"]["var"] else ""
        w(f"| {var}{mark} | {a:,.0f} | {b:,.0f} | {b / a:.2f}× | {dist:.3f} |")
    w("")
    w("7-Zip 命令：`<binary> b -mmt1 -md25` 和 `<binary> b -mmt<N> -md25`，取 “Tot:” 行最后一列（综合评分 Rating）。")
    w("")

    w("## 附录 B. 其他变体和对照")
    w("")
    w("| 项 | 变体 | 线程 | 中位数 | 说明 |")
    w("|---|---|---:|---:|---|")
    for metric in ("stream-copy", "stream-triad"):
        for var in variants(run, metric):
            for t in (1, nproc):
                v = med(run, metric, var, t)
                note = (
                    f"数组 {int(env['stream_compliant_n']):,} 个 double（≥ 4 倍 L3）"
                    if var == "compliant"
                    else "STREAM 默认 1000 万个 double（主测法）"
                )
                w(f"| {metric} | {var} | {t} | {fmt(metric, v)} | {note} |")
    for metric in ("lat-l1", "lat-l2", "lat-mem"):
        for var in variants(run, metric):
            v = med(run, metric, var, 1)
            hk = med(run, metric + "-hugekb", var, 1)
            note = "4K 页（主测法）" if var == "4k" else f"MADV_HUGEPAGE，进程大页 {hk:,.0f} kB"
            w(f"| {metric} | {var} | 1 | {fmt(metric, v)} | {note} |")
    one = med(run, "c2c-oneway", "cpu0-cpu1", 2)
    w(f"| 核间单程 | cpu0-cpu1 | 2 | {fmt('c2c', one)} | 往返 ÷ 2，很多工具（如 c2clat）打印的是这个 |")
    w("")
    w("STREAM 编译：`gcc -O3 -fopenmp -DNTIMES=10`，`OMP_PROC_BIND=spread`。STREAM 每次内部跑 10 轮取最好值，5 遍取中位数是对这 5 个“最好值”取中位数。")
    w("")

    w("## 附录 C. 改进测法")
    w("")
    for line in [
        "矩阵乘法给出“占理论峰值 %”，并固定库、矩阵大小和是否预热；调优好的 BLAS 大矩阵单核通常明显高于截图。",
        "内存延迟同时给 4K 页和 2 MiB 大页结果，并记录 THP 设置；页大小对 1 GiB 随机访问影响很大。",
        "STREAM 同时给默认数组和合规数组（每个数组 ≥ 4 倍末级缓存）的结果。",
        "核间延迟同时给往返和单程，写清口径；x86 .large 两个 vCPU 是同一物理核，要比跨核需用 xlarge 以上并按 `lscpu -e` 选不同 CORE。",
        "x86 .large 的“双核”是 1 核 2 线程，表头应写“全部 vCPU”，并注明超线程。",
        "同一机型多开几次机器取分布：.large 和别人共享宿主机的 L3 和内存带宽，机器之间的差异比 5 遍之间大。",
        "固定全部工具版本（sysbench、7-Zip 包、OpenBLAS、numpy、gcc），报告里写出。",
        "最省事的办法是向客户要原始命令和系统镜像，照着跑。",
    ]:
        w(f"- {line}")
    w("")

    w("## 附录 D. 运行时间和估算费用")
    w("")
    if timing.get("launch_time") and timing.get("terminated_at"):
        t0 = datetime.fromisoformat(timing["launch_time"].replace("Z", "+00:00"))
        t1 = datetime.fromisoformat(timing["terminated_at"].replace("Z", "+00:00"))
        hours = (t1 - t0).total_seconds() / 3600
        price = PRICES["instance"].get(itype)
        ebs = PRICES["gp3_per_gb_month"] * PRICES["root_volume_gb"] / 730
        nat_hours = hours
        if timing.get("nat_created_at") and timing.get("nat_deleted_at"):
            n0 = datetime.fromisoformat(timing["nat_created_at"].replace("Z", "+00:00"))
            n1 = datetime.fromisoformat(timing["nat_deleted_at"].replace("Z", "+00:00"))
            nat_hours = (n1 - n0).total_seconds() / 3600
        nat = PRICES["nat_gateway_per_hour"] * nat_hours + PRICES["nat_gateway_per_gb"] * PRICES["nat_gb_estimate"]
        cost = hours * ((price or 0) + PRICES["public_ipv4_per_hour"] + ebs) + nat
        w(f"开机 {timing['launch_time']}，删除完成 {timing['terminated_at']}，共 {hours * 60:.1f} 分钟。")
        w(
            f"估算费用 ≈ ${cost:.3f}（实例 ${price}/h + NAT 网关 ${PRICES['nat_gateway_per_hour']}/h 和约 {PRICES['nat_gb_estimate']} GB 流量"
            f" + 弹性 IP ${PRICES['public_ipv4_per_hour']}/h + 16 GB gp3；NAT 网关按实际存在时长计，没记录时按实例时长近似，"
            "价格见 `config/prices.json`，以 AWS 价格页为准）。"
        )
    else:
        w("没有 timing.json，无法估算。")
    w("")
    return "\n".join(L)


def latest_runs(results):
    runs = {}
    for env_file in sorted(Path(results).glob("*/*/env.txt")):
        run_dir = env_file.parent
        if not (run_dir / "raw").is_dir():
            continue
        runs.setdefault(run_dir.parent.name, []).append(run_dir)
    return runs


def render_summary(results):
    runs = latest_runs(results)
    loaded = {t: [load_run(d) for d in ds] for t, ds in sorted(runs.items())}
    cols = [(t, r) for t, rs in loaded.items() for r in rs]
    L = ["# 全部运行汇总", "", "每列是一次完整运行（主测法，5 遍中位数）。由 `tools/report.py --summary` 生成。", ""]
    L.append("| 项 | 截图 m7g.large | " + " | ".join(f"{t}<br>`{r['dir'].name.split('-')[0]}`" for t, r in cols) + " |")
    L.append("|---|---:|" + "---:|" * len(cols))
    cells = [main_cells(r) for _, r in cols]
    rows = []
    for metric, _, label in CPU_ROWS:
        rows.append((label + " 单核", REFERENCE[metric]["t1"], [c[metric]["t1"] for c in cells], metric))
        rows.append((label + " 全部 vCPU", REFERENCE[metric]["tall"], [c[metric]["tall"] for c in cells], metric))
        rows.append((label + " 加速比", REFERENCE[metric]["speedup"], [c[metric]["speedup"] for c in cells], "speedup"))
    for metric, _, label in mem_rows({"l1_test_bytes": 0, "l2_test_bytes": 0, "mem_test_bytes": 1 << 30}):
        label = re.sub(r"（0 KiB）", "", label)
        rows.append((label, REFERENCE[metric], [c[metric]["value"] for c in cells], metric))
    for label, ref, vals, metric in rows:
        f = (lambda v: f"{v:.3f}×" if v else "—") if metric == "speedup" else (lambda v, m=metric: fmt(m, v))
        ref_s = f"{ref}×" if metric == "speedup" else fmt(metric, ref)
        L.append(f"| {label} | {ref_s} | " + " | ".join(f(v) for v in vals) + " |")
    L.append("")
    L.append("L1/L2 延迟的测试大小按各机型缓存自动识别（L1d÷2、L2÷2），见各自报告。x86 机型的“全部 vCPU”是超线程。")
    L.append("")
    multi = [(t, idx) for t in loaded if len(loaded[t]) > 1 for idx in [[i for i, (tt, _) in enumerate(cols) if tt == t]]]
    for t, idx in multi:
        diffs = []
        for label, _, vals, _ in rows:
            vs = [vals[i] for i in idx if vals[i]]
            if len(vs) > 1 and (max(vs) - min(vs)) / min(vs) > 0.10:
                diffs.append(f"{label} {(max(vs) - min(vs)) / min(vs) * 100:.0f}%")
        note = "、".join(diffs) if diffs else "没有超过 10% 的项"
        L.append(f"{t} 开了 {len(idx)} 次机器。开机之间相差超过 10% 的项：{note}。同一台机器 5 遍之间的波动见各报告第 5 节。")
    L.append("")
    L.append("")
    L.append("各次运行的报告：")
    L.append("")
    for t, r in cols:
        L.append(f"- [{t} / {r['dir'].name}]({t}/{r['dir'].name}/report.md)")
    L.append("")
    return "\n".join(L)


def main(argv):
    if len(argv) == 3 and argv[1] == "--summary":
        out = Path(argv[2]) / "SUMMARY.md"
        out.write_text(render_summary(argv[2]))
        print(f"wrote {out}")
        return 0
    if len(argv) == 2:
        run = load_run(argv[1])
        out = Path(argv[1]) / "report.md"
        out.write_text(render_run(run))
        print(f"wrote {out}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
