"""Small offline Qwen inference transport for the isolated product demo."""

import argparse
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import signal
import socketserver
from experiments.m55.snapshot import verify_model


def validate(data):
    messages = data["messages"]
    if not (
        data["model"] == "base"
        and data["temperature"] == 0
        and data["chat_template_kwargs"] == {"enable_thinking": False}
        and type(data["max_tokens"]) is int
        and 1 <= data["max_tokens"] <= 16
        and [m["role"] for m in messages] == ["system", "user"]
        and all(
            set(m) == {"role", "content"} and type(m["content"]) is str
            for m in messages
        )
    ):
        raise ValueError("invalid request")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            self.connection.settimeout(5)
            n = int(self.headers["Content-Length"])
            if self.path != "/v1/chat/completions" or not 0 < n <= 16384:
                raise ValueError()
            data = json.loads(self.rfile.read(n))
            validate(data)
            body = json.dumps(self.server.generate(data)).encode()
        except Exception:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start(folder, model):
    import torch
    from transformers import AutoTokenizer, Qwen3_5ForConditionalGeneration

    verify_model(model)
    torch.set_num_threads(2)
    torch.manual_seed(5801)
    tokenizer = AutoTokenizer.from_pretrained(model, local_files_only=True)
    lm = Qwen3_5ForConditionalGeneration.from_pretrained(
        model, dtype=torch.bfloat16, local_files_only=True, attn_implementation="sdpa"
    ).eval()

    def generate(data):
        prompt = tokenizer.apply_chat_template(
            data["messages"],
            tokenize=False,
            enable_thinking=False,
            add_generation_prompt=True,
        )
        x = tokenizer(prompt, return_tensors="pt")
        n = x.input_ids.shape[1]
        if n + data["max_tokens"] > 1024:
            raise ValueError()
        with torch.inference_mode():
            ids = lm.generate(
                **x,
                max_new_tokens=data["max_tokens"],
                do_sample=False,
                pad_token_id=tokenizer.eos_token_id,
            )[0, n:]
        content = tokenizer.decode(ids, skip_special_tokens=True)
        return dict(
            model="base",
            choices=[
                dict(
                    message=dict(role="assistant", content=content),
                    finish_reason="stop" if len(ids) < data["max_tokens"] else "length",
                )
            ],
            usage=dict(
                prompt_tokens=n, completion_tokens=len(ids), total_tokens=n + len(ids)
            ),
        )

    os.chdir(folder)
    sock = Path("vllm.sock")
    with socketserver.UnixStreamServer(str(sock), Handler) as server:
        node = sock.stat().st_ino
        server.generate = generate
        sock.chmod(0o666)
        signal.signal(signal.SIGTERM, lambda *_: stop())
        print("ready", flush=True)
        try:
            server.serve_forever()
        finally:
            if sock.is_socket() and sock.stat().st_ino == node:
                sock.unlink()


def stop():
    raise SystemExit(0)


if __name__ == "__main__":
    from tools.shop_demo.state import load, ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    args = parser.parse_args()
    state = args.state.resolve()
    owner, _ = load(ROOT, state)
    if not owner["options"].get("product_recall") or state.stat().st_mode & 0o077:
        parser.error("private recall demo required")
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        CUDA_VISIBLE_DEVICES="",
    )
    start(state / "inference", args.model.resolve())
