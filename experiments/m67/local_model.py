"""CPU-only Qwen worker for the four public M6.7 shopping menus.

Reuse the demo's UDS chat contract. Concurrent connections wait for one
inference slot. There is no replay, response cache or external provider.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import resource
import signal
import socketserver
import threading
from time import monotonic_ns

from experiments.m55.protocol import MODEL, REVISION, WEIGHT_SHA
from experiments.m55.snapshot import verify_model
from experiments.m511.cpu import Handler, stop

# Fixed public catalogue offsets. The correct slot rotates across the menus.
MENUS = (
    ("保温杯", (2, 7, 9, 13)),
    ("切菜板", (9, 13, 2, 7)),
    ("运动水瓶", (13, 9, 7, 2)),
    ("杯刷", (7, 2, 13, 9)),
)
LIMIT = 16
THREADS = 2


def bodies():
    from shop_agent_stack.product_recall import Slate

    system = "每组需求各选一个最合适的候选，按组顺序只输出大写字母，多组以英文逗号隔开。候选已按相关性排序。没有合适候选时只输出 ?。"
    return [
        dict(
            model="base",
            temperature=0,
            top_p=1,
            seed=5801,
            max_tokens=LIMIT,
            chat_template_kwargs={"enable_thinking": False},
            messages=[
                dict(role="system", content=system),
                dict(role="user", content=Slate((((hint,), ids),)).render()),
            ],
        )
        for hint, ids in MENUS
    ]


def result(text, prompt, generated, stopped):
    return dict(
        model="base",
        choices=[
            dict(
                message=dict(role="assistant", content=text),
                finish_reason="stop" if stopped else "length",
            )
        ],
        usage=dict(
            prompt_tokens=prompt,
            completion_tokens=generated,
            total_tokens=prompt + generated,
        ),
    )


def serial(infer):
    allowed = bodies()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="qwen")

    def run(data, start):
        acquired = monotonic_ns()
        response = infer(data)
        end = monotonic_ns()
        response["timing"] = dict(
            queue_ms=(acquired - start) / 1e6, infer_ms=(end - acquired) / 1e6
        )
        return response

    def generate(data):
        if data not in allowed:
            raise ValueError("only frozen public shopping menus are accepted")
        return pool.submit(run, data, monotonic_ns()).result()

    return generate


def load(model):
    verify_model(model)
    os.environ.update(
        CUDA_VISIBLE_DEVICES="",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",
    )
    import torch
    import transformers

    torch.set_num_threads(THREADS)
    torch.set_num_interop_threads(1)
    torch.manual_seed(5801)
    tokenizer = transformers.AutoTokenizer.from_pretrained(model, local_files_only=True)
    lm = transformers.Qwen3_5ForConditionalGeneration.from_pretrained(
        model, dtype=torch.bfloat16, local_files_only=True, attn_implementation="sdpa"
    ).eval()

    def infer(data):
        prompt = tokenizer.apply_chat_template(
            data["messages"],
            tokenize=False,
            enable_thinking=False,
            add_generation_prompt=True,
        )
        x = tokenizer(prompt, return_tensors="pt")
        n = x.input_ids.shape[1]
        if n + LIMIT > 1024:
            raise ValueError("prompt too long")
        with torch.inference_mode():
            ids = lm.generate(
                **x,
                max_new_tokens=LIMIT,
                do_sample=False,
                pad_token_id=tokenizer.eos_token_id,
            )[0, n:]
        text = tokenizer.decode(ids, skip_special_tokens=True)
        return result(text, n, len(ids), len(ids) < LIMIT)

    generate = serial(infer)
    for body in bodies():
        generate(body)
    return generate, dict(
        model=MODEL,
        revision=REVISION,
        weight_sha256=WEIGHT_SHA,
        torch=torch.__version__,
        transformers=transformers.__version__,
        device=str(lm.device),
        dtype=str(lm.dtype),
        threads=torch.get_num_threads(),
        interop_threads=torch.get_num_interop_threads(),
        slots=1,
        max_tokens=LIMIT,
        decode="greedy",
        thinking=False,
        warmup_requests=len(MENUS),
        warmup_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )


class Worker(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    request_queue_size = 64

    def __init__(self, *args, **kwargs):
        self.pending = set()
        self.lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        # Register before dispatch, including threads still parsing the HTTP
        # request and clients that timed out during generation.
        with self.lock:
            self.pending.add(request)
        request.settimeout(5)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            with self.lock:
                self.pending.discard(request)


class ModelHandler(Handler):
    def do_GET(self):
        if self.path != "/idle":
            self.send_error(404)
            return
        with self.server.lock:
            idle = self.server.pending == {self.connection}
        body = json.dumps(
            dict(
                idle=idle,
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def check_paths(sock, metadata):
    if (
        not sock.is_absolute()
        or metadata.parent != sock.parent
        or sock == metadata
        or len(os.fsencode(sock)) >= 108
        or sock.parent.stat().st_uid != os.getuid()
        or sock.parent.stat().st_mode & 0o077
        or any(os.path.lexists(path) for path in (sock, metadata))
    ):
        raise ValueError("use fresh absolute paths in one private directory")


def serve(model, sock, metadata):
    check_paths(sock, metadata)
    generate, info = load(model)
    with Worker(str(sock), ModelHandler) as server:
        node = sock.stat().st_ino
        try:
            sock.chmod(0o600)
            server.generate = generate
            signal.signal(signal.SIGTERM, lambda *_: stop())
            with metadata.open("x") as f:
                json.dump(info, f, sort_keys=True)
            print("ready", flush=True)
            server.serve_forever()
        finally:
            if sock.is_socket() and sock.stat().st_ino == node:
                sock.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("serve",))
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    args = parser.parse_args()
    serve(args.model, args.socket, args.metadata)
