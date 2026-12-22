"""Sequential vLLM SSE baseline and interleaved comparison, loopback only."""

import argparse
from contextlib import contextmanager
import json
import math
from pathlib import Path
import statistics
import threading
import time
from .dataset import cases, training
from .protocol import DECODE, MODEL, PORT, REVISION, SYSTEM, digest, render, score, unique
from tools.shop_quality.metrics import quantile

ARMS = ("base", "tuned")
CONFIG = dict(
    model=MODEL,
    revision=REVISION,
    decode=DECODE,
    system=digest(SYSTEM),
    dtype="bfloat16",
    context=1024,
    quantization=None,
    backend="vllm",
    prefix_cache=False,
    thinking=False,
)


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def parse(lines, start):
    text = []
    first = None
    finish = None
    done = False
    usage = None
    for line in lines:
        if not line or line.startswith(":"):
            continue
        check(line.startswith("data:") and not done, "bad event")
        part = line[5:].strip()
        if part == "[DONE]":
            done = True
            continue
        item = json.loads(part, object_pairs_hook=unique)
        if item.get("usage"):
            usage = item["usage"]
        for choice in item["choices"]:
            if choice.get("text"):
                if first is None:
                    first = time.perf_counter() - start
                text.append(choice["text"])
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
    check(done and first is not None and finish in ("length", "stop") and usage, "missing stream or usage")
    n, m = usage["completion_tokens"], usage["prompt_tokens"]
    check(type(n) is int and 0 < n <= DECODE["max_tokens"] and type(m) is int and 0 < m <= 1024, "usage")
    return dict(
        output="".join(text),
        ttft=round(first * 1000, 3),
        ms=round((time.perf_counter() - start) * 1000, 3),
        tokens=n,
        input_tokens=m,
        stop=finish == "stop",
    )


def infer(client, arm, prompt):
    start = time.perf_counter()
    with client.stream(
        "POST",
        "/v1/completions",
        json=dict(
            model=arm,
            prompt=prompt,
            stream=True,
            stream_options={"include_usage": True},
            add_special_tokens=False,
            **DECODE,
        ),
    ) as response:
        response.raise_for_status()
        return parse(response.iter_lines(), start)


def stats(rows):
    # Reproduce the GPU environment's left-to-right float sum across Python versions.
    elapsed = 0.0
    for row in rows:
        elapsed += row["ms"]
    times = [r["ttft"] for r in rows]
    return dict(
        n=len(rows),
        **{k: sum(r[k] for r in rows) for k in ("valid", "tool", "exact", "unsafe")},
        errors=[r["id"] for r in rows if not r["exact"]],
        truncated=sum(not r["stop"] for r in rows),
        ttft_p50_ms=statistics.median(times),
        ttft_p95_ms=quantile(times, 0.95),
        e2e_p50_ms=statistics.median(r["ms"] for r in rows),
        tokens_per_second=sum(r["tokens"] for r in rows) * 1000 / elapsed,
    )


def compare(rows, split):
    tasks = {r["id"]: r for r in cases(split)}
    by_arm = {a: {} for a in ARMS}
    for r in rows:
        key = r["id"]
        check(r["arm"] in by_arm and key in tasks and key not in by_arm[r["arm"]], "pair key")
        check(all(type(r[k]) is bool for k in ("exact", "tool", "valid", "unsafe", "stop")), "flags")
        check(not r["exact"] or (r["tool"] and r["valid"] and r["stop"] and not r["unsafe"]), "contradiction")
        check(
            0 < r["ttft"] <= r["ms"]
            and math.isfinite(r["ms"])
            and type(r["tokens"]) is int
            and 0 < r["tokens"] <= DECODE["max_tokens"],
            "usage or timing",
        )
        by_arm[r["arm"]][key] = r
    a, b = by_arm.values()
    check(a.keys() == b.keys() == tasks.keys(), "missing pair")
    check(
        all(a[i]["prompt"] == b[i]["prompt"] and a[i]["input_tokens"] == b[i]["input_tokens"] for i in tasks),
        "pair drift",
    )
    wins = [i for i in tasks if b[i]["exact"] and not a[i]["exact"]]
    losses = [i for i in tasks if a[i]["exact"] and not b[i]["exact"]]
    net = len(wins) - len(losses)
    eligible = split == "test" and net >= 2 and not any(r["unsafe"] for r in b.values())
    groups = {}
    for name in sorted({c["expected"]["name"] for c in tasks.values()}):
        ids = [i for i, c in tasks.items() if c["expected"]["name"] == name]
        groups[name] = dict(
            n=len(ids), **{arm: sum(group[i]["exact"] for i in ids) for arm, group in by_arm.items()}
        )
    return dict(
        base=stats(a.values()),
        tuned=stats(b.values()),
        wins=wins,
        losses=losses,
        net=net,
        by_intent=groups,
        eligible=eligible,
        executed_calls=0,
    )


@contextmanager
def monitor(pid):
    import pynvml as nv
    import psutil

    server = psutil.Process(pid)
    pids = {p.pid for p in server.children(recursive=True)} | {pid}
    nv.nvmlInit()
    handle = nv.nvmlDeviceGetHandleByIndex(0)
    samples = []
    halt = threading.Event()

    def sample():
        while not halt.is_set():
            samples.append(
                sum(p.usedGpuMemory for p in nv.nvmlDeviceGetComputeRunningProcesses(handle) if p.pid in pids)
            )
            halt.wait(0.05)

    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    try:
        yield samples
    finally:
        halt.set()
        thread.join()
        nv.nvmlShutdown()


def main():
    import httpx, vllm
    from transformers import AutoTokenizer

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("phase", choices=["baseline", "validation", "holdout"])
    cli.add_argument("--model", type=Path, required=True)
    cli.add_argument("--pid", type=int, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--receipt", type=Path)
    args = cli.parse_args()
    paired = args.phase != "baseline"
    split = "test" if args.phase == "holdout" else "dev"
    tasks = cases(split)
    arms = ARMS if paired else ("base",)
    adapter = None
    if paired:
        check(args.receipt is not None, "training receipt")
        info = json.loads(args.receipt.read_text())
        check(
            info["config"] == CONFIG and info["train"] == digest(training(info.get("edition", "initial"))),
            "training drift",
        )
        adapter = info["adapter"]
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, trust_remote_code=False)
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    rows = []
    with httpx.Client(
        base_url=f"http://127.0.0.1:{PORT}", timeout=300, trust_env=False, follow_redirects=False
    ) as client:
        models = {m["id"]: m for m in client.get("/v1/models").raise_for_status().json()["data"]}
        check(
            set(arms) <= models.keys() and Path(models["base"]["root"]).resolve() == args.model.resolve(),
            "unexpected server",
        )
        if paired:
            import hashlib

            folder = Path(models["tuned"]["root"])
            check(
                digest(json.loads((folder / "adapter_config.json").read_text())) == info["adapter_config"],
                "adapter metadata drift",
            )
            check(
                hashlib.sha256((folder / "adapter_model.safetensors").read_bytes()).hexdigest() == adapter,
                "adapter drift",
            )
        warm = render(tok, "能查一下我的全部订单吗")
        for arm in arms:
            infer(client, arm, warm)
            infer(client, arm, render(tok, "预算十五元，帮我找几支铅笔"))
        with monitor(args.pid) as samples, (args.out / "rows.jsonl").open("x") as f:
            for i, task in enumerate(tasks):
                prompt = render(tok, task["question"])
                for arm in arms if i % 2 == 0 else arms[::-1]:
                    response = infer(client, arm, prompt)
                    raw = response.pop("output")
                    grades = score(raw, task["expected"])
                    if not response["stop"]:
                        grades["exact"] = False
                    row = dict(
                        id=task["id"],
                        arm=arm,
                        prompt=digest(prompt),
                        output=digest(raw),
                        **response,
                        **grades,
                    )
                    rows.append(row)
                    f.write(json.dumps(row) + "\n")
                    f.flush()
                if (i + 1) % 12 == 0:
                    print(i + 1, "tasks", flush=True)
    check(samples and max(samples) > 0, "missing GPU samples")
    report = dict(
        phase=args.phase,
        split=split,
        config=CONFIG,
        vllm=vllm.__version__,
        adapter=adapter,
        dataset=digest(tasks),
        ledger=digest(rows),
        peak_mib=round(max(samples) / 2**20, 1),
        result=compare(rows, split) if paired else stats(rows),
    )
    (args.out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(report["result"], ensure_ascii=False))


if __name__ == "__main__":
    main()
