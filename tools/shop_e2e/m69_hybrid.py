"""Serial fault rehearsal on this checkout's disposable offline M6.3 demo."""

import os
import re

from tools.shop_demo import runtime
from tools.shop_demo.state import ROOT, load, locked

STATE = ROOT / ".local/m63-demo"
TEST = "tests/test_p3c_live.py::test_"


def check_target(flags, phase):
    if not (
        phase == "ready"
        and flags.get("fixture") is True
        and flags.get("seed_import") is True
        and flags.get("model_network") is False
        and flags.get("retrieval") == "hybrid"
    ):
        raise ValueError("expected a ready, isolated hybrid fixture")


def check_one(stdout):
    # The two tests are opt-in. A successful exit with only skips is not evidence.
    if not re.fullmatch(
        r"1 passed in \d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?",
        stdout.strip().split("\n")[-1],
    ):
        raise ValueError("expected exactly one passing live test")


def sequence(step):
    step("normal")
    step("versions")
    try:
        step("stop")
        step("fallback")
    finally:
        # Also handle a stop that timed out after reaching the daemon.
        try:
            step("start")
        except runtime.DemoError:
            # Starting the same container is idempotent. Keep the original
            # fault visible to the caller even after a successful retry.
            step("start")
            step("recover")
            raise
        step("recover")


def publication_cli(agent, project):
    # Never ask Compose to reconcile a running project's network layout.
    network = project + "_business"
    if network not in agent["NetworkSettings"]["Networks"]:
        raise ValueError("fixture business network missing")
    return [
        *runtime.DOCKER,
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        network,
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,size=96m",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{STATE}/accounts.json:/run/secrets/test_accounts:ro",
        "-v",
        f"{STATE}/index-key:/run/secrets/index_key:ro",
        "-e",
        "SHOP_AGENT_STACK_P3C_LIVE=true",
        agent["Image"],
    ]


def run():
    with locked(ROOT, STATE):
        owner, spec = load(ROOT, STATE)
        project = owner["project"]
        life = runtime._life(STATE)
        check_target(owner["options"], life["phase"])
        if not life.get("volumes"):
            raise ValueError("unbound fixture")
        runtime.local_engine(STATE)

        def healthy():
            current = runtime.resources(STATE, project)
            runtime.require_volumes(life, current)
            if not runtime._status(STATE, owner, spec, current)["ready"]:
                raise ValueError("demo not healthy")
            return current["container"]

        containers = healthy()

        def service(name):
            (item,) = [
                row
                for row in containers
                if row["Config"]["Labels"]["com.docker.compose.service"] == name
            ]
            return item

        # Pin the daemon operations to the exact container IDs we verified.
        milvus, agent = service("milvus")["Id"], service("agent")

        def step(stage):
            if stage in ("stop", "start"):
                args = ["stop", "--timeout", "12"] if stage == "stop" else ["start"]
                runtime.command(STATE, "m69-" + stage, [*runtime.DOCKER, *args, milvus])
                return
            enable = ["-e", "SHOP_AGENT_STACK_P3C_LIVE=true"]
            if stage == "versions":
                cli = publication_cli(agent, project)
                test = "publication_revision_withdrawal_and_index_isolation"
            else:
                outage = "true" if stage == "fallback" else "false"
                cli = [
                    *runtime.DOCKER,
                    "exec",
                    *enable,
                    "-e",
                    "SHOP_AGENT_STACK_P3C_OUTAGE=" + outage,
                    agent["Id"],
                ]
                test = "hybrid_availability"
            output = runtime.command(
                STATE,
                "m69-" + stage,
                [
                    *cli,
                    "python",
                    "-B",
                    "-m",
                    "pytest",
                    "-q",
                    "--color=no",
                    "-p",
                    "no:cacheprovider",
                    TEST + test,
                ],
                timeout=500,
            )
            check_one(output)
            print(stage, "1/1", flush=True)

        sequence(step)
        healthy()


if __name__ == "__main__":
    run()
