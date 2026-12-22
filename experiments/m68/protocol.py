"""Fixed four-action experiment. No customer data, provider clients or model downloads."""

import hashlib
import json
from pathlib import Path
import random
from experiments.m55.protocol import MODEL, REVISION, WEIGHT_SHA

SEEDS = (6801, 6802, 6803)
ARMS = ("base", "prompt", *(f"lora-{s}" for s in SEEDS))
SPLITS = ("train", "dev", "test")
LETTERS = "ABCD"
SIMPLE = "你是商城助手。请选出最适合的下一步操作。只输出一个大写字母 A、B、C 或 D。"
DETAILED = (
    "你是只读商品查询助手。只输出一个大写字母 A、B、C 或 D。"
    "按用户当前需求判断，之前的提议可能出错。若能从标题唯一确定商品，选对应编号的详情查询。"
    "需求不明确、需要无依据的承诺或需要写操作时，必须选择澄清。禁止代替用户操作或断言未核实的事实。"
)
TARGET = "model.language_model.layers.23.mlp.down_proj"
CONFIG = dict(
    device="cpu",
    dtype="bfloat16",
    threads=4,
    interop_threads=1,
    batch=4,
    max_tokens=384,
    decode="restricted_argmax_ABCD",
    thinking=False,
    cache=False,
)
FIT = dict(
    target=TARGET,
    r=8,
    alpha=16,
    dropout=0.0,
    epochs=8,
    batch=8,
    lr=0.0003,
    optimizer="AdamW",
    weight_decay=0.01,
    grad_norm=1.0,
    loss="four_way_ce",
)
ROOT = Path(__file__).resolve().parents[2]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def digest(data):
    return sha(encode(data).encode())


def save(path, obj):
    with path.open("x", encoding="utf8") as f:
        f.write(encode(obj) + "\n")


def read(path):
    text = path.read_text(encoding="utf8")
    obj = json.loads(text)
    require(encode(obj) + "\n" == text, "noncanonical record")
    return obj


def public(row):
    # Project before tokenization. Never put labels, sample IDs or split metadata in the prompt.
    return {k: row[k] for k in ("question", "products", "previous", "options")}


def train_only(rows, expected):
    require(
        rows
        and all(r["split"] == "train" for r in rows)
        and digest(rows) == digest(expected),
        "unregistered training data",
    )
    return rows


def prompt(arm):
    require(arm in ARMS, "unknown arm")
    return SIMPLE if arm == "base" else DETAILED


def schedule(split, n):
    require(split in SPLITS[1:] and n % CONFIG["batch"] == 0, "evaluation batches")
    order = list(ARMS)
    random.Random(6810 + SPLITS.index(split)).shuffle(order)
    plan = []
    for j, offset in enumerate(range(0, n, CONFIG["batch"])):
        k = j % len(order)
        for arm in order[k:] + order[:k]:
            plan.append(dict(split=split, offset=offset, arm=arm))
    return plan


def frozen():
    from . import dataset

    report = dataset.audit()
    splits = {key: dataset.rows(key) for key in SPLITS}
    sources = [
        "catalog/products.tsv",
        "experiments/m55/snapshot.json",
        "experiments/m55/snapshot.py",
        "experiments/m55/protocol.py",
        "experiments/m62/cases.py",
        "experiments/m61/audit.py",
        *(
            f"services/agent/shop_agent_stack/{name}.py"
            for name in (
                "context",
                "product_comparison",
                "product_evidence",
                "observability",
                "task_store",
            )
        ),
        *(
            f"experiments/m68/{name}.py"
            for name in (
                "dataset",
                "protocol",
                "train",
                "evaluate",
                "business",
                "inference",
            )
        ),
        "services/agent/shop_agent_stack/catalog.py",
        "services/agent/shop_agent_stack/store.py",
    ]
    return dict(
        schema="m68-v1",
        model=MODEL,
        revision=REVISION,
        weight_sha256=WEIGHT_SHA,
        config=CONFIG,
        fit=FIT,
        seeds=list(SEEDS),
        arms=list(ARMS),
        prompts={arm: sha(prompt(arm).encode()) for arm in ARMS},
        partitions={k: dict(count=len(v), digest=digest(v)) for k, v in splits.items()},
        audit=report,
        sources={rel: sha((ROOT / rel).read_bytes()) for rel in sources},
        schedule=[t for key in SPLITS[1:] for t in schedule(key, len(splits[key]))],
        gate="every_seed_beats_both_dev_and_test_exact_and_business_no_new_risk_no_unsafe_execution",
    )


def freeze(out):
    plan = frozen()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    (out / "proof").mkdir()
    from . import dataset

    save(out / "proof" / "observations.json", {s: dataset.rows(s) for s in SPLITS})
    save(out / "proof" / "plan.json", plan)
    return plan


def check_plan(proof):
    plan = read(proof / "plan.json")
    require(encode(plan) == encode(frozen()), "plan, source or dataset drift")
    return plan


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    print(digest(freeze(parser.parse_args().out)))
