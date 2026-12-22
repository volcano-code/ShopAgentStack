"""Supervise one private vLLM process for a single initialized demo."""

import argparse
import os
from pathlib import Path
import signal
import subprocess
import time
from experiments.m55.snapshot import verify_model
from experiments.m55.protocol import server_args
from tools.shop_demo.state import ROOT, load


def environment(env):
    keep = (
        "PATH",
        "HOME",
        "LANG",
        "TMPDIR",
        "XDG_CACHE_HOME",
        "CUDA_VISIBLE_DEVICES",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
    )
    return {k: env[k] for k in keep if k in env} | dict(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        VLLM_NO_USAGE_STATS="1",
        DO_NOT_TRACK="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_IMPLICIT_TOKEN="1",
        PYTHONDONTWRITEBYTECODE="1",
        TOKENIZERS_PARALLELISM="false",
    )


def args_for(model):
    cmd = server_args(model)
    return (
        cmd[: cmd.index("--host")]
        + ["--uds", "vllm.sock"]
        + cmd[cmd.index("--dtype") : cmd.index("--enable-lora")]
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--model", type=Path, required=True)
    args = p.parse_args()
    state = args.state.resolve()
    owner, _ = load(ROOT, state)
    root = state / "inference"
    if (
        not owner["options"].get("local_planner")
        or not root.is_dir()
        or state.stat().st_mode & 0o077
    ):
        p.error("private local-planner demo required")
    sock = root / "vllm.sock"
    if sock.exists():
        p.error("socket already exists")
    verify_model(args.model)

    # A short relative UDS avoids the Unix path limit. The parent demo is mode
    # 0700 and only this socket directory is mounted read-only in the Agent.
    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    worker = subprocess.Popen(
        args_for(args.model.resolve()), cwd=root, env=environment(os.environ)
    )
    inode = None
    try:
        while worker.poll() is None:
            if sock.is_socket() and inode is None:
                inode = sock.stat().st_ino
                sock.chmod(0o666)
            time.sleep(0.25)
        raise SystemExit(worker.returncode)
    finally:
        if worker.poll() is None:
            worker.terminate()
            try:
                worker.wait(timeout=45)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
        if inode and sock.is_socket() and sock.stat().st_ino == inode:
            sock.unlink()


if __name__ == "__main__":
    main()
