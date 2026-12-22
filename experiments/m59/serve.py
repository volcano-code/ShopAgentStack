"""Same isolated M5.6 server and pinned weights with a smaller GPU reservation."""

from experiments.m56 import serve


def small(model):
    cmd = original(model)
    cmd[cmd.index("--gpu-memory-utilization") + 1] = "0.31"
    return cmd


if __name__ == "__main__":
    original = serve.args_for
    serve.args_for = small
    serve.main()
