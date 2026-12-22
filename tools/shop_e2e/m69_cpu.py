"""CPU transport for an isolated mixed planner + product browser rehearsal.

The archived M5.11 product service and its 16-token contract stay immutable.
This service accepts the two existing deterministic request shapes over the
private fixture socket. No HTTP port, external provider or fallback.
"""

import argparse
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import signal
from socketserver import UnixStreamServer

from experiments.m55.snapshot import verify_model
from experiments.m67.local_model import result
from tools.shop_demo.state import ROOT, load

LIMITS = {5517: 128, 5801: 16}


def validate(body):
    seed = body.get("seed")
    cap = LIMITS.get(seed, 0) if type(seed) is int else 0
    messages = body.get("messages")
    if not (
        set(body)
        == {
            "model",
            "temperature",
            "top_p",
            "seed",
            "max_tokens",
            "chat_template_kwargs",
            "messages",
        }
        and body["model"] == "base"
        and type(body["temperature"]) in (int, float)
        and body["temperature"] == 0
        and type(body["top_p"]) in (int, float)
        and body["top_p"] == 1
        and type(body["max_tokens"]) is int
        and 1 <= body["max_tokens"] <= cap
        and isinstance(body["chat_template_kwargs"], dict)
        and set(body["chat_template_kwargs"]) == {"enable_thinking"}
        and body["chat_template_kwargs"]["enable_thinking"] is False
        and isinstance(messages, list)
        and len(messages) == 2
        and all(
            isinstance(m, dict)
            and set(m) == {"role", "content"}
            and m["role"] == role
            and type(m["content"]) is str
            for role, m in zip(("system", "user"), messages)
        )
    ):
        raise ValueError("unsupported local inference request")


def engine(model):
    verify_model(model)
    os.environ.update(
        CUDA_VISIBLE_DEVICES="",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
    )
    import torch
    from transformers import AutoTokenizer, Qwen3_5ForConditionalGeneration

    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(model, local_files_only=True)
    lm = Qwen3_5ForConditionalGeneration.from_pretrained(
        model, dtype=torch.bfloat16, local_files_only=True, attn_implementation="sdpa"
    ).eval()

    def infer(body):
        limit = body["max_tokens"]
        text = tokenizer.apply_chat_template(
            body["messages"],
            tokenize=False,
            enable_thinking=False,
            add_generation_prompt=True,
        )
        inputs = tokenizer(text, return_tensors="pt")
        n = inputs.input_ids.shape[1]
        if n + limit > 1024:
            raise ValueError("context budget exceeded")
        torch.manual_seed(body["seed"])
        with torch.inference_mode():
            ids = lm.generate(
                **inputs,
                max_new_tokens=limit,
                do_sample=False,
                pad_token_id=tokenizer.eos_token_id,
            )[0, n:]
        return result(
            tokenizer.decode(ids, skip_special_tokens=True),
            n,
            len(ids),
            len(ids) < limit,
        )

    return infer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            self.connection.settimeout(5)
            length = int(self.headers["Content-Length"])
            if self.path != "/v1/chat/completions" or not 0 < length <= 16384:
                raise ValueError()
            body = json.loads(self.rfile.read(length))
            validate(body)
            response = json.dumps(self.server.infer(body)).encode()
        except (KeyError, AttributeError, TypeError, ValueError, TimeoutError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    args = parser.parse_args()
    state = args.state.resolve()
    owner, _ = load(ROOT, state)
    flags = owner["options"]
    folder = state / "inference"
    if (
        state.stat().st_mode & 0o077
        or folder.is_symlink()
        or not folder.is_dir()
        or flags.get("model_network") is not False
        or not all(
            flags.get(k) is True for k in ("fixture", "local_planner", "local_shopping")
        )
    ):
        parser.error("private offline shopping and planner fixture required")
    infer = engine(args.model.resolve())
    os.chdir(folder)
    sock = Path("vllm.sock")

    def stop(*_):
        raise SystemExit(0)

    with UnixStreamServer(str(sock), Handler) as server:
        inode = sock.stat().st_ino
        try:
            signal.signal(signal.SIGTERM, stop)
            server.infer = infer
            sock.chmod(
                0o666
            )  # Container UID differs. Parent state directory is private.
            print("ready", flush=True)
            server.serve_forever()
        finally:
            if sock.is_socket() and sock.stat().st_ino == inode:
                sock.unlink()


if __name__ == "__main__":
    main()
