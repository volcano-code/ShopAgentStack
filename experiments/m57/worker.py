"""Private CPU inference subprocess. Only fixed synthetic prompts are supplied by study.py."""

import json
from pathlib import Path
import sys
import time
from experiments.m55.snapshot import verify_model

SYSTEM = """从候选商品中按用户用途挑商品。只输出一个大写字母。用户明确要两件或比较两件时，只输出两个大写字母，用英文逗号隔开。没有合适品类、指代不清时只输出 ? 。预算交给后端核对，不据此排除。不要解释。"""


def main(path):
    import torch
    from transformers import AutoTokenizer, Qwen3_5ForConditionalGeneration

    verify_model(path)
    torch.set_num_threads(8)
    torch.manual_seed(5701)
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = Qwen3_5ForConditionalGeneration.from_pretrained(
        path, dtype=torch.bfloat16, local_files_only=True, attn_implementation="sdpa"
    ).eval()
    print("ready", flush=True)
    for line in sys.stdin:
        entry = json.loads(line)
        prompt = tok.apply_chat_template(
            [dict(role="system", content=SYSTEM), dict(role="user", content=entry)],
            tokenize=False,
            enable_thinking=False,
            add_generation_prompt=True,
        )
        x = tok(prompt, return_tensors="pt")
        n = x.input_ids.shape[1]
        if n > 1000:
            raise ValueError("input too long")
        start = time.monotonic()
        with torch.inference_mode():
            ids = model.generate(
                **x, max_new_tokens=8, do_sample=False, pad_token_id=tok.eos_token_id
            )[0, n:]
        choice = tok.decode(ids, skip_special_tokens=True) if len(ids) < 8 else ""
        print(
            json.dumps([choice, n, len(ids), round((time.monotonic() - start) * 1000)]),
            flush=True,
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
