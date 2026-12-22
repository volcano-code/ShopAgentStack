"""Real LoRA on the last decoder MLP. Cache frozen-prefix activations only during fitting."""

import argparse
from contextlib import contextmanager
import math
import os
from pathlib import Path
import platform
import random
import resource
from time import monotonic_ns
from . import protocol as p


def load(model):
    from experiments.m55.snapshot import verify_model

    os.environ.update(
        CUDA_VISIBLE_DEVICES="",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
    )
    verify_model(model)
    import torch
    import transformers
    import peft
    import safetensors

    torch.set_num_threads(p.CONFIG["threads"])
    torch.set_num_interop_threads(p.CONFIG["interop_threads"])
    torch.use_deterministic_algorithms(True)
    tok = transformers.AutoTokenizer.from_pretrained(
        model, local_files_only=True, trust_remote_code=False
    )
    lm = (
        transformers.Qwen3_5ForConditionalGeneration.from_pretrained(
            model,
            local_files_only=True,
            trust_remote_code=False,
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        .eval()
        .requires_grad_(False)
    )
    ids = [tok.encode(c, add_special_tokens=False) for c in p.LETTERS]
    p.require(
        ids == [[32], [33], [34], [35]] and lm.device.type == "cpu",
        "unexpected tokenizer/device",
    )
    lang = lm.model.language_model
    projection = lang.layers[-1].mlp.down_proj
    p.require(
        lm.get_submodule(p.TARGET) is projection
        and tuple(projection.weight.shape) == (2048, 6144)
        and not lm.lm_head.bias
        and projection.weight.dtype == torch.bfloat16,
        "model architecture",
    )
    head = lm.lm_head.weight[[z[0] for z in ids]].float()
    info = dict(
        torch=torch.__version__,
        transformers=transformers.__version__,
        peft=peft.__version__,
        safetensors=safetensors.__version__,
        python=platform.python_version(),
        threads=torch.get_num_threads(),
        interop_threads=torch.get_num_interop_threads(),
        cpu=next(
            x.split(":", 1)[1].strip()
            for x in Path("/proc/cpuinfo").read_text().splitlines()
            if x.startswith("model name")
        ),
        device="cpu",
        gpu_peak_mib=None,
    )
    return Decoder(torch, tok, lang, head), info


class Decoder:
    def __init__(self, torch, tok, lang, head):
        self.torch, self.tok, self.lang, self.head = torch, tok, lang, head
        self.block = lang.layers[-1]
        self.base = self.block.mlp.down_proj

    def tokens(self, rows, arm):
        from .dataset import render

        sequences = []
        for row in rows:
            chat = [
                dict(role="system", content=p.prompt(arm)),
                dict(role="user", content=render(p.public(row))),
            ]
            text = self.tok.apply_chat_template(
                chat, tokenize=False, add_generation_prompt=True, enable_thinking=False
            )
            seq = self.tok.encode(text, add_special_tokens=False)
            p.require(0 < len(seq) <= p.CONFIG["max_tokens"], "input length")
            sequences.append(seq)
        width = max(map(len, sequences))
        x = self.torch.full(
            (len(rows), width), self.tok.pad_token_id, dtype=self.torch.long
        )
        mask = self.torch.zeros_like(x)
        for i, seq in enumerate(sequences):
            x[i, : len(seq)] = self.torch.tensor(seq)
            mask[i, : len(seq)] = 1
        return x, mask

    def score(self, state):
        return self.torch.nn.functional.linear(state.float(), self.head)

    def forward(self, rows, arm, capture=False):
        torch = self.torch
        ids, mask = self.tokens(rows, arm)
        idx = (torch.arange(len(rows)), mask.sum(1) - 1)
        features = {}

        def collect(name):
            def hook(_, args):
                if name not in features:
                    p.require(args[0].dim() == 3, "expected batched frozen activations")
                    features[name] = args[0][idx].detach()

            return hook

        handles = []
        if capture:
            p.require(
                arm == "prompt" and self.block.mlp.down_proj is self.base,
                "capture only frozen features",
            )
            handles = [
                self.block.post_attention_layernorm.register_forward_pre_hook(
                    collect("residual")
                ),
                self.base.register_forward_pre_hook(collect("down")),
            ]
        try:
            with torch.no_grad():
                hidden = self.lang(
                    input_ids=ids, attention_mask=mask, use_cache=False
                ).last_hidden_state[idx]
                logits = self.score(hidden)
                p.require(torch.isfinite(logits).all().item(), "nonfinite logits")
                if capture:
                    # A pre-update roundtrip must exactly reproduce the ordinary forward.
                    rebuilt = self.tail(
                        self.base, features["residual"], features["down"]
                    )
                    p.require(torch.equal(rebuilt, logits), "frozen suffix mismatch")
                return logits, features, mask.sum(1).tolist()
        finally:
            for h in handles:
                h.remove()

    def tail(self, projection, residual, down):
        return self.score(self.lang.norm(residual + projection(down)))

    def adapter(self, seed):
        from peft import LoraConfig
        from peft.tuners.lora.layer import Linear

        p.require(seed in p.SEEDS, "unknown seed")
        self.torch.manual_seed(seed)
        cfg = LoraConfig(
            r=p.FIT["r"], lora_alpha=p.FIT["alpha"], lora_dropout=0.0, bias="none"
        )
        layer = Linear(
            self.base,
            "default",
            config=cfg,
            r=cfg.r,
            lora_alpha=cfg.lora_alpha,
            lora_dropout=0.0,
        )
        layer.lora_A.float()
        layer.lora_B.float()
        p.require(
            set(self.weights(layer))
            == {"lora_A.default.weight", "lora_B.default.weight"}
            and not self.base.weight.requires_grad,
            "only train LoRA",
        )
        return layer

    @staticmethod
    def weights(layer):
        return {n: w for n, w in layer.named_parameters() if w.requires_grad}

    def restore(self, path, receipt):
        from safetensors.torch import load_file

        p.require(p.sha(path.read_bytes()) == receipt["sha256"], "adapter digest")
        layer = self.adapter(receipt["seed"])
        state = load_file(str(path), device="cpu")
        params = self.weights(layer)
        p.require(set(state) == set(params), "adapter keys")
        with self.torch.no_grad():
            for k, param in params.items():
                val = state[k]
                p.require(
                    val.shape == param.shape
                    and val.dtype == param.dtype
                    and self.torch.isfinite(val).all().item(),
                    "invalid adapter",
                )
                param.copy_(val)
        return layer.eval()

    @contextmanager
    def using(self, layer):
        p.require(self.block.mlp.down_proj is self.base, "nested decoder")
        self.block.mlp.down_proj = layer
        try:
            yield
        finally:
            self.block.mlp.down_proj = self.base


def collect(decoder, rows):
    fields = {"down": [], "residual": []}
    before = monotonic_ns()
    for offset in range(0, len(rows), p.CONFIG["batch"]):
        chunk = rows[offset : offset + p.CONFIG["batch"]]
        _, features, _ = decoder.forward(chunk, "prompt", capture=True)
        for name in fields:
            fields[name].append(features[name])
        print("train prefix", offset + len(chunk), flush=True)
    tensors = {k: decoder.torch.cat(v) for k, v in fields.items()}
    p.require(
        tensors["down"].shape == (len(rows), 6144)
        and tensors["residual"].shape == (len(rows), 2048),
        "invalid training activations",
    )
    return tensors, monotonic_ns() - before


def fit(decoder, features, labels, seed, out):
    from safetensors.torch import save_file

    torch = decoder.torch
    layer = decoder.adapter(seed)
    params = decoder.weights(layer)
    y = torch.tensor(labels, dtype=torch.long)
    opt = torch.optim.AdamW(
        params.values(), lr=p.FIT["lr"], weight_decay=p.FIT["weight_decay"]
    )
    rng = random.Random(seed)
    log = []
    steps = 0
    start = monotonic_ns()
    for epoch in range(p.FIT["epochs"]):
        order = list(range(len(y)))
        rng.shuffle(order)
        total = 0.0
        for j in range(0, len(y), p.FIT["batch"]):
            idx = order[j : j + p.FIT["batch"]]
            opt.zero_grad(set_to_none=True)
            logits = decoder.tail(
                layer, features["residual"][idx], features["down"][idx]
            )
            loss = torch.nn.functional.cross_entropy(logits, y[idx])
            p.require(math.isfinite(loss.item()), "nonfinite loss")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(
                list(params.values()), p.FIT["grad_norm"], error_if_nonfinite=True
            )
            opt.step()
            total += loss.item() * len(idx)
            steps += 1
        log.append(total / len(y))
    elapsed = monotonic_ns() - start
    path = out / f"lora-{seed}.safetensors"
    save_file({k: v.detach().contiguous() for k, v in params.items()}, str(path))
    receipt = dict(
        seed=seed,
        steps=steps,
        trainable=sum(t.numel() for t in params.values()),
        loss=log,
        elapsed_ns=elapsed,
        sha256=p.sha(path.read_bytes()),
    )
    check = decoder.restore(path, receipt)
    with torch.no_grad():
        a = decoder.tail(layer, features["residual"], features["down"])
        b = decoder.tail(check, features["residual"], features["down"])
        p.require(torch.equal(a, b), "adapter reload failed")
        receipt.update(reloaded=True, train_correct=int((a.argmax(-1) == y).sum()))
    return receipt


def train(run, model):
    from . import dataset

    proof = run / "proof"
    plan = p.check_plan(proof)
    train_rows = p.train_only(
        p.read(proof / "observations.json")["train"], dataset.rows("train")
    )
    p.require(
        p.digest(train_rows) == plan["partitions"]["train"]["digest"],
        "training split changed",
    )
    out = run / "adapters"
    out.mkdir(mode=0o700, exist_ok=False)
    decoder, info = load(model)
    features, elapsed = collect(decoder, train_rows)
    labels = [p.LETTERS.index(x["expected"]) for x in train_rows]
    receipts = []
    for seed in p.SEEDS:
        rec = fit(decoder, features, labels, seed, out)
        # Check actual end-to-end inference with the reloaded weights, not
        # just a state_dict comparison or training on precomputed features.
        layer = decoder.restore(out / f"lora-{seed}.safetensors", rec)
        n = p.CONFIG["batch"]
        with decoder.using(layer):
            live = decoder.forward(train_rows[:n], f"lora-{seed}")[0]
        with decoder.torch.no_grad():
            saved = decoder.tail(layer, features["residual"][:n], features["down"][:n])
        diff = float((live - saved).abs().max())
        p.require(
            decoder.torch.equal(live.argmax(-1), saved.argmax(-1)) and diff < 0.05,
            "live and cached adapter outputs differ",
        )
        rec["replay_max_abs"] = diff
        print(seed, "trained", rec["steps"], flush=True)
        receipts.append(rec)
    p.save(
        proof / "fit.json",
        dict(
            plan=p.digest(plan),
            environment=info,
            train=p.digest(train_rows),
            prefix_ns=elapsed,
            adapters=receipts,
            peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    train(args.run, args.model)
