"""Check the local toolchain and integrity of both evaluation suites."""
import hashlib
import json
import re
import shutil
import subprocess
import sys

from tools.shop_quality import m3_tasks
from .runtime import DOCKER, environment
from .state import ROOT


def _available(cmd, *, pattern=None):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15, env=environment())
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and (pattern is None or
        bool(re.search(pattern, result.stdout + result.stderr)))


def check():
    # Match the documented baseline. No login, downloads, model calls or project creation.
    results = {
        "jdk17": _available(["javac", "-version"], pattern=r"javac 17\b"),
        "maven_jdk17": _available(["mvn", "-version"], pattern=r"Java version: 17\b"),
        "node24": _available(["node", "--version"], pattern=r"^v24\."),
        "npm": _available(["npm", "--version"]),
        "compose": _available([*DOCKER, "compose", "version", "--short"]),
        "docker": _available([*DOCKER, "info", "--format", "{{.ServerVersion}}"]),
        "python": sys.version_info >= (3, 12),
    }
    ev = ROOT / "evaluation"
    try:
        suite = json.loads((ev / "shopping-dialogues-v1.json").read_bytes())
        canonical = json.dumps(suite, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
        results["shopping_manifest"] = (hashlib.sha256(canonical).hexdigest() ==
                                        json.loads((ev / "shopping-split-manifest.json").read_bytes())["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        results["shopping_manifest"] = False
    try:
        results["m3_manifest"] = all(m3_tasks.batches(split, directory=ev) for split in ("dev", "frozen"))
    except (OSError, ValueError, KeyError, TypeError, m3_tasks.probe.ProbeError):
        results["m3_manifest"] = False
    return {"checks": results, "ok": all(results.values()),
            "workspace_free_gib": round(shutil.disk_usage(ROOT).free / 2**30, 1),
            "requires_model_key": False}
