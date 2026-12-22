"""Local demo: build -> init -> up -> status -> stop. No existing environment is adopted."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from . import runtime
from .state import ROOT, init, validate_state

JAVA_TESTS = ("OrderOwnershipTest,CartPricingTest,AgentOperationTest,OrderEvidenceTest,RefundServiceTest,"
              "ProductQueryServiceTest,SupportServiceTest,CatalogManagementServiceTest,FulfillmentServiceTest,DemoImportTest,DemoImportAccessTest,DemoImportTemplateTest")


def build() -> None:
    """Build only checkout artifacts; initialized demos use immutable private snapshots."""
    for name in ("mvn", "npm"):
        if shutil.which(name) is None:
            raise ValueError("build requires Maven/JDK17 and Node/npm; see docs/local-demo-m14.md")
    commands = [["mvn", "-B", "-ntp", "-f", "services/commerce/pom.xml", "-Ddocker.skip=true", "-DskipTests=false",
                 "-Dtest=" + JAVA_TESTS, "-Dsurefire.failIfNoSpecifiedTests=false", "-pl", "mall-portal,mall-admin", "-am", "clean", "verify"],
                ["npm", "--prefix", "apps/web", "ci"], ["npm", "--prefix", "apps/web", "run", "build"]]
    for args in commands:
        subprocess.run(args, cwd=ROOT, env=runtime.environment(), check=True, timeout=1200)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("doctor", help="check local tools and dataset without starting services")
    actions.add_parser("build", help="build the current checkout, not a running demo's files")
    for action in ("init", "up", "status", "stop", "destroy", "seed-preview", "seed-apply", "backup", "backup-inspect", "restore", "backup-keygen"):
        sub = actions.add_parser(action)
        sub.add_argument("--state", type=Path, default=ROOT / ".local/demo")
        if action in ("backup", "backup-inspect", "restore", "backup-keygen"):
            sub.add_argument("--key-file", required=True, type=Path, help="private local 32-byte recovery key; never paste it")
        if action == "backup":
            sub.add_argument("--output", required=True, type=Path)
        if action in ("backup-inspect", "restore"):
            sub.add_argument("--archive", required=True, type=Path)
        if action == "restore":
            sub.add_argument("--port", required=True, type=int)
            sub.add_argument("--confirm", required=True, help="full verified backup SHA256; target must be new")
        if action == "init":
            sub.add_argument("--retrieval", choices=("bm25", "hybrid"), default="bm25")
            sub.add_argument("--port", type=int, default=18030)
            sub.add_argument("--enable-seed-import", action="store_true", help="enable administrator-only synthetic import APIs in this NEW demo")
            sub.add_argument("--enable-seed-review-ui", action="store_true", help="also serve private review data to current administrators; requires --enable-seed-import")
            sub.add_argument("--local-planner",action="store_true",help="allow only local Qwen skill planning over a private socket with --fixture")
            sub.add_argument("--deterministic-selection", action="store_true",
                             help="use the first authorized basket with --product-recall")
            sub.add_argument("--product-recall", action="store_true", help="use the isolated local BGE product index with --local-shopping")
            sub.add_argument("--local-shopping",action="store_true",help="enable the separate read-only local product selector with --local-planner")
            sub.add_argument("--a2a", action="store_true", help="enable private A2A policy planning for --fixture")
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument("--fixture", action="store_true", help="explicit non-AI scripted demo; never a real-model fallback")
            mode.add_argument("--allow-model-network", action="store_true", help="allow Agent public egress; no model calls are made by this CLI")
        if action == "seed-preview":
            sub.add_argument("--publish-policies", action="store_true", help="separate publication plan; review all policy text before confirming")
        if action == "seed-apply":
            sub.add_argument("--preview", required=True)
            sub.add_argument("--confirm", required=True)
        if action == "destroy":
            sub.add_argument("--confirm", required=True, help="exact project name; this explicitly deletes this demo's volumes")
    args = parser.parse_args(argv)
    try:
        if args.action == "doctor":
            from .doctor import check
            report = check()
            print(json.dumps(report, indent=2))
            return 0 if report["ok"] else 1
        if args.action == "build":
            build()
            return 0
        state = validate_state(ROOT, args.state.absolute())
        if args.action in ("backup", "backup-inspect", "restore", "backup-keygen"):
            from . import backup
            if args.action == "backup-keygen":
                result = backup.crypto.keygen(backup.path_in_private_area(args.key_file))
            elif args.action == "backup":
                result = backup.backup(state, args.output, args.key_file)
            elif args.action == "backup-inspect":
                result = backup.inspect(args.archive, args.key_file)
            else:
                result = backup.restore(args.archive, args.key_file, state, args.port, args.confirm)
        elif args.action == "init":
            owner = init(ROOT, state, {"retrieval": args.retrieval, "port": args.port,
                         "fixture": args.fixture, "model_network": args.allow_model_network, **({"seed_import": True} if args.enable_seed_import else {}),
                         **({"a2a": True} if args.a2a else {}),
                         **({"local_planner":True} if args.local_planner else {}),
                         **({"deterministic_selection": True} if args.deterministic_selection else {}),
                         **({"product_recall": True} if args.product_recall else {}),
                         **({"local_shopping":True} if args.local_shopping else {}),
                         **({"seed_review_ui": True} if args.enable_seed_review_ui else {})})
            result = {"initialized": True, "project": owner["project"], "credentials_file": str(state / "accounts.json"),
                      "next": "python -m tools.shop_demo up --state " + str(state)}
        elif args.action in ("seed-preview", "seed-apply"):
            from . import seed
            result = seed.preview(state, publish=args.publish_policies) if args.action == "seed-preview" else seed.apply(state, args.preview, args.confirm)
        elif args.action == "destroy":
            result = runtime.destroy(state, args.confirm)
        else:
            result = getattr(runtime, args.action)(state)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ImportError, tarfile.TarError, OSError, ValueError, KeyError, TypeError, runtime.DemoError, subprocess.SubprocessError) as exc:
        # Error text may include no raw service response; subprocess output stays in private logs.
        print("shop-demo refused: " + type(exc).__name__ + "; inspect docs/local-demo-m14.md and private state/logs", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
