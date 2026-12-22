"""Start a loopback-only vLLM endpoint for the experiment."""

import argparse
import os
from pathlib import Path
from .protocol import server_args
from .snapshot import verify_model


def main():
    p = argparse.ArgumentParser()
    p.add_argument("model", type=Path)
    p.add_argument("--adapter", type=Path)
    args = p.parse_args()
    if not (args.model / "config.json").is_file() or (
        args.adapter and not (args.adapter / "adapter_model.safetensors").is_file()
    ):
        p.error("local model/adapter directory required")
    verify_model(args.model)
    os.environ.update(
        HF_HUB_OFFLINE="1", VLLM_NO_USAGE_STATS="1", DO_NOT_TRACK="1", HF_HUB_DISABLE_TELEMETRY="1"
    )
    cmd = server_args(args.model.resolve(), args.adapter.resolve() if args.adapter else None)
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
