"""One GPU, supervised assistant-token LoRA on reviewed synthetic training rows only."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import time
from .protocol import MODEL, REVISION, SEED, WEIGHT_SHA, digest, render
from .dataset import cases, checked, training
from .evaluate import CONFIG, check

PARAMS = dict(
    seed=SEED,
    rank=16,
    alpha=32,
    dropout=0.0,
    epochs=3,
    batch=6,
    accumulation=2,
    lr=0.00015,
    warmup=3,
    weight_decay=0.01,
    max_grad_norm=1.0,
)
TARGET = r"model\.language_model\.layers\.\d+\.(?:self_attn\.(?:q|k|v|o)_proj|mlp\.(?:gate|up|down)_proj)"


def example(tok, row):
    prefix = tok.encode(render(tok, row["question"]), add_special_tokens=False)
    answer = json.dumps(row["expected"], ensure_ascii=False, separators=(",", ":"))
    suffix = tok.encode(answer, add_special_tokens=False) + [tok.eos_token_id]
    check(len(prefix) + len(suffix) <= 1024 and len(suffix) <= 80, "context budget")
    return prefix + suffix, len(prefix)


def batch_loss(torch, base, examples):
    # Right padding. Project only supervised positions into the large vocabulary.
    width = max(len(ids) for ids, _ in examples)
    x = torch.zeros(len(examples), width, dtype=torch.long)
    mask = torch.zeros_like(x)
    targets = torch.zeros_like(x, dtype=torch.bool)
    for i, (ids, start) in enumerate(examples):
        x[i, : len(ids)] = torch.tensor(ids)
        mask[i, : len(ids)] = 1
        targets[i, start : len(ids)] = True
    x = x.cuda()
    hidden = base.model.language_model(
        input_ids=x, attention_mask=mask.cuda(), use_cache=False
    ).last_hidden_state
    active = targets[:, 1:].cuda()
    logits = base.lm_head(hidden[:, :-1][active])
    return torch.nn.functional.cross_entropy(logits.float(), x[:, 1:][active])


def main():
    import torch, transformers, peft
    from transformers import AutoTokenizer, Qwen3_5ForConditionalGeneration
    from peft import LoraConfig, get_peft_model

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--edition", choices=("initial", "focused"), default="initial")
    args = parser.parse_args()
    train_rows = training(args.edition)
    if args.edition == "focused":
        check(
            digest(train_rows)
            == json.loads(Path(__file__).with_name("reviewed.json").read_text())["focused"],
            "supplement review",
        )
    from .audit import audit_rows

    report = json.loads(args.baseline.read_text())
    rows = [json.loads(line) for line in args.baseline.with_name("rows.jsonl").read_text().splitlines()]
    check(audit_rows(report, rows) == report["result"], "baseline ledger")
    check(
        report["phase"] == "baseline"
        and report["dataset"] == digest(cases("dev"))
        and report["config"] == CONFIG
        and report["result"]["n"] == 48,
        "baseline required",
    )
    check(
        digest(checked()) == json.loads(Path(__file__).with_name("reviewed.json").read_text())["data"],
        "review required",
    )
    check(torch.cuda.is_available() and torch.cuda.is_bf16_supported(), "BF16 CUDA required")
    check(torch.cuda.mem_get_info()[0] > 24 * 2**30, "insufficient free GPU memory")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    from .snapshot import verify_model

    verify_model(args.model)
    transformers.set_seed(SEED)
    tok = AutoTokenizer.from_pretrained(args.model, local_files_only=True, trust_remote_code=False)
    examples = [example(tok, row) for row in train_rows]
    base = Qwen3_5ForConditionalGeneration.from_pretrained(
        args.model,
        local_files_only=True,
        trust_remote_code=False,
        dtype=torch.bfloat16,
        device_map={"": "cuda:0"},
        attn_implementation="sdpa",
    )
    cfg = LoraConfig(
        r=PARAMS["rank"],
        lora_alpha=PARAMS["alpha"],
        lora_dropout=PARAMS["dropout"],
        target_modules=TARGET,
        bias="none",
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(base, cfg)
    model.train()
    trainable = [p for p in model.parameters() if p.requires_grad]
    count = sum(p.numel() for p in trainable)
    check(
        count > 0
        and all(
            "lora_" in n and "language_model.layers." in n
            for n, p in model.named_parameters()
            if p.requires_grad
        ),
        "unexpected trainable weights",
    )
    print("trainable", count, flush=True)
    lr = PARAMS["lr"]
    optim = torch.optim.AdamW(trainable, lr=lr, weight_decay=PARAMS["weight_decay"])
    b = PARAMS["batch"]
    acc = PARAMS["accumulation"]
    steps = len(examples) * PARAMS["epochs"] // (b * acc)
    warm = PARAMS["warmup"]
    sched = torch.optim.lr_scheduler.LambdaLR(
        optim,
        lambda step: (step + 1) / warm
        if step < warm
        else 0.5 * (1 + math.cos(math.pi * (step - warm) / (steps - warm))),
    )
    rng = random.Random(SEED)
    start = time.monotonic()
    losses = []
    for epoch in range(PARAMS["epochs"]):
        rng.shuffle(examples)
        batch_losses = []
        for i in range(0, len(examples), b):
            loss = batch_loss(torch, base, examples[i : i + b])
            check(torch.isfinite(loss).item(), "nonfinite loss")
            batch_losses.append(loss.item())
            (loss / acc).backward()
            if (i // b + 1) % acc == 0:
                torch.nn.utils.clip_grad_norm_(trainable, PARAMS["max_grad_norm"], error_if_nonfinite=True)
                optim.step()
                sched.step()
                optim.zero_grad(set_to_none=True)
            if len(batch_losses) % 10 == 0:
                print(
                    epoch + 1,
                    len(batch_losses),
                    sum(batch_losses[-10:]) / 10,
                    round(time.monotonic() - start, 1),
                    flush=True,
                )
        losses.append(sum(batch_losses) / len(batch_losses))
    folder = args.out / "adapter"
    model.save_pretrained(folder, safe_serialization=True, save_embedding_layers=False)
    meta = folder / "adapter_config.json"
    config = json.loads(meta.read_text())
    config.update(base_model_name_or_path=MODEL, revision=REVISION)
    meta.write_text(json.dumps(config, indent=2) + "\n")
    adapter = hashlib.sha256((folder / "adapter_model.safetensors").read_bytes()).hexdigest()
    receipt = dict(
        config=CONFIG,
        base_sha=WEIGHT_SHA,
        baseline=report["ledger"],
        train=digest(train_rows),
        edition=args.edition,
        adapter=adapter,
        adapter_config=digest(config),
        params=PARAMS,
        target=TARGET,
        trainable=count,
        steps=steps,
        epoch_loss=losses,
        seconds=time.monotonic() - start,
        allocated_peak_mib=torch.cuda.max_memory_allocated() / 2**20,
        versions=dict(torch=torch.__version__, transformers=transformers.__version__, peft=peft.__version__),
    )
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
