"""Check checkout inputs independently of the release checker."""

import json
from pathlib import Path
import shlex

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
FILES = (
    "services/agent/Dockerfile",
    "services/agent/requirements.lock",
    "services/agent/requirements-observability.txt",
    "apps/web/package-lock.json",
    "services/commerce/pom.xml",
    "docs/m512-release.md",
    "docs/m60-release.md",
    "docs/m69-freeze.md",
    "tools/shop_e2e/m69_cpu.py",
    "tools/shop_e2e/m69_hybrid.py",
    "tools/shop_e2e/tests/test_m69_freeze.py",
    "tools/shop_e2e/m54_refund.py",
    "services/agent/tests/test_p3c_live.py",
    "THIRD_PARTY_NOTICES.md",
    "LICENSE",
    "catalog/products.tsv",
    "services/agent/shop_agent_stack/product_recall.py",
    "services/agent/shop_agent_stack/product_language.py",
    "services/agent/shop_agent_stack/product_ranking.py",
    "services/agent/shop_agent_stack/product_choices.py",
    "services/agent/shop_agent_stack/product_constraints.py",
    "services/agent/shop_agent_stack/product_evidence.py",
    "services/agent/shop_agent_stack/product_budget.py",
    "experiments/m61/audit.py",
    "experiments/m61/catalog_sync.py",
    "docs/m62-ablation.md",
    "experiments/m62/study.py",
    "experiments/m62/report.py",
    "experiments/m62/probe.py",
    "experiments/m62/dashboard.html",
    "experiments/m62/archive-v1.json",
    "experiments/m62/test_report.py",
    "docs/m62r-repair.md",
    "experiments/m62r/selector.py",
    "experiments/m62r/retrieval.py",
    "experiments/m62r/grade.py",
    "experiments/m62r/contracts.py",
    "services/agent/shop_agent_stack/product_choices.py",
    "services/agent/shop_agent_stack/product_ranking.py",
    "tools/shop_e2e/m62r_sku.py",
    "experiments/m62r/protocol.py",
    "experiments/m62r/study.py",
    "experiments/m62r/order_probe.py",
    "docs/m63-long-tasks.md",
    "experiments/m63/__init__.py",
    "experiments/m63/cases.py",
    "experiments/m63/grade.py",
    "experiments/m63/study.py",
    "experiments/m63/live.py",
    "experiments/m63/test_grade.py",
    "experiments/m63/test_recovery.py",
    "docs/m64-evaluation.md",
    "experiments/m64/__init__.py",
    "experiments/m64/blind.py",
    "experiments/m64/design.py",
    "experiments/m64/grade.py",
    "experiments/m64/protocol.py",
    "experiments/m64/rehearse.py",
    "experiments/m64/report.py",
    "experiments/m64/review_ui.py",
    "experiments/m64/study.py",
    "experiments/m64/test_admission.py",
    "experiments/m64/test_blind.py",
    "experiments/m64/test_design.py",
    "experiments/m64/test_report.py",
    "docs/m68-training.md",
    "experiments/m55/protocol.py",
    "experiments/m55/snapshot.py",
    "experiments/m55/snapshot.json",
    "services/agent/shop_agent_stack/catalog.py",
    "experiments/m68/__init__.py",
    "experiments/m68/dataset.py",
    "experiments/m68/protocol.py",
    "experiments/m68/train.py",
    "experiments/m68/evaluate.py",
    "experiments/m68/business.py",
    "experiments/m68/inference.py",
    "experiments/m68/test_split.py",
    "experiments/m68/test_protocol.py",
    "experiments/m68/test_evaluate.py",
    "experiments/m68/test_inference.py",
    "experiments/m68/test_business.py",
    "docs/m67-runtime.md",
    "experiments/m67/__init__.py",
    "experiments/m67/study.py",
    "experiments/m67/protocol.py",
    "experiments/m67/driver.py",
    "experiments/m67/faults.py",
    "experiments/m67/test_faults.py",
    "experiments/m67/reconnect.py",
    "experiments/m67/test_reconnect.py",
    "services/agent/tests/test_observability_integration.py",
    "services/agent/tests/test_m67_timing.py",
    "services/agent/shop_agent_stack/observability.py",
    "services/agent/shop_agent_stack/observability_core.py",
    "experiments/m67/test_study.py",
    "experiments/m67/local_model.py",
    "experiments/m67/test_local_model.py",
    "experiments/m67/catalog_probe.py",
    "experiments/m67/test_catalog_probe.py",
    "services/agent/shop_agent_stack/run_lease.py",
    "services/agent/shop_agent_stack/run_metrics.py",
    "services/agent/tests/test_run_lease.py",
    "tools/shop_e2e/m54_load.py",
    "tools/shop_e2e/m54_faults.py",
    "tools/shop_observability/m54_report.py",
    "docs/m66-collaboration.md",
    "experiments/m66/__init__.py",
    "experiments/m66/cases.py",
    "experiments/m66/study.py",
    "experiments/m66/transport.py",
    "experiments/m66/test_cases.py",
    "experiments/m66/test_study.py",
    "experiments/m66/test_transport.py",
    "experiments/m66/test_topics.py",
    "apps/web/workspace-tests/basket-review.spec.ts",
    "experiments/m66/tool_cost.py",
    "experiments/m66/test_tool_cost.py",
    "services/agent/shop_agent_stack/specialists.py",
    "services/agent/shop_agent_stack/skills.py",
    "services/agent/shop_agent_stack/basket_review.py",
    "services/agent/shop_agent_stack/supervisor.py",
    "services/agent/shop_agent_stack/supervisor_runtime.py",
    "services/agent/shop_agent_stack/policy_delegation.py",
    "services/agent/tests/test_specialists_m66.py",
    "services/agent/tests/test_basket_review_m66.py",
    "services/agent/tests/test_a2a_m43.py",
    "services/policy_planner/server.py",
    "docs/m65-memory.md",
    "experiments/m65/__init__.py",
    "experiments/m65/cases.py",
    "experiments/m65/study.py",
    "experiments/m65/test_cases.py",
    "experiments/m65/test_recall.py",
    "services/agent/shop_agent_stack/shopping_memory.py",
    "services/agent/shop_agent_stack/memory_scope.py",
    "services/agent/shop_agent_stack/memory_context.py",
    "services/agent/shop_agent_stack/memory_recall.py",
    "services/agent/shop_agent_stack/context_budget.py",
    "services/agent/tests/test_memory_scope_storage.py",
    "services/agent/tests/test_memory_scope_recall.py",
    "apps/web/src/ShoppingMemory.tsx",
    "apps/web/src/shopping-memory.css",
    "apps/web/workspace-tests/memory-scopes.spec.ts",
    "services/agent/shop_agent_stack/task_plan.py",
    "services/agent/shop_agent_stack/task_store.py",
    "services/agent/shop_agent_stack/shopping_step.py",
    "services/agent/shop_agent_stack/harness.py",
    "services/agent/shop_agent_stack/store.py",
    "services/agent/shop_agent_stack/app.py",
    "services/agent/tests/test_task_plan.py",
    "services/agent/tests/test_task_store.py",
    "services/agent/tests/test_shopping_step.py",
    "deploy/mysql/migrations/013-operation-policy.sql",
    "services/commerce/shop-agent-stack-after-sale/src/main/java/com/macro/mall/shopagentstack/AgentOperationService.java",
    "services/commerce/shop-agent-stack-after-sale/src/main/java/com/macro/mall/shopagentstack/PolicyService.java",
    "apps/web/src/AgentWorkspace.tsx",
    "apps/web/e2e/after-sale.spec.ts",
    "tools/shop_e2e/m63_study.py",
    "tools/shop_e2e/m63_confirm.py",
    "tools/shop_e2e/m63_restart.py",
    "services/agent/shop_agent_stack/local_shop.py",
    "services/agent/shop_agent_stack/runtime.py",
    "tools/shop_quality/m512.py",
)
EXPERIMENTS = (
    "experiments/m58",
    "experiments/m59",
    "experiments/m510",
    "experiments/m511",
    "experiments/m5116",
    "experiments/m61",
    "experiments/m62",
    "experiments/m62r",
    "experiments/m63",
    "experiments/m64",
    "experiments/m65",
    "experiments/m66",
    "experiments/m67",
    "experiments/m68",
)


def commands(job):
    workflow = yaml.safe_load((ROOT / ".github/workflows/shop-quality.yml").read_text())
    return [step["run"] for step in workflow["jobs"][job]["steps"] if "run" in step]


def test_input_manifest_matches_build():
    dockerfile = (ROOT / "services/agent/Dockerfile").read_text()
    copied = {
        f"services/agent/{name}"
        for line in dockerfile.splitlines()
        if line.startswith("COPY requirements")
        for name in shlex.split(line)[1:-1]
    }
    assert "services/agent/requirements-observability.txt" in copied
    (manifest,) = (
        shlex.split(line)
        for run in commands("agent")
        for line in run.splitlines()
        if line.startswith("git ls-files")
    )
    assert copied <= set(manifest)
    assert "services/agent/requirements-otel.txt" not in manifest


def test_offline_suites_have_independent_execution_counts():
    (run,) = (c for c in commands("agent") if "m58.xml" in c)
    assert "--network none --read-only" in run
    assert '"$GITHUB_WORKSPACE:/checkout:ro"' in run
    assert "--tmpfs /tmp:rw" in run and "| tee artifacts/agent/shopping.txt" in run
    args = shlex.split(run.replace("\\\n", " "))
    script = args[args.index("-ec") + 1]
    lines = [shlex.split(line) for line in script.splitlines() if line.strip()]
    tests = [line for line in lines if line[:3] == ["python", "-m", "pytest"]]
    reports = {
        "m58.xml": {"evaluation/test_m58_evaluate.py"},
        **{f"{Path(s).name}.xml": {s} for s in EXPERIMENTS[1:]},
        "m69.xml": {"tools/shop_e2e/tests/test_m69_freeze.py"},
    }
    assert len(tests) == len(reports)
    for report, suites in reports.items():
        (test,) = (t for t in tests if f"--junitxml=/tmp/{report}" in t)
        assert {
            s for s in test if s.startswith(("evaluation/", "experiments/", "tools/"))
        } == suites
        assert "no:cacheprovider" in test and "--strict-markers" in test
        assert lines[lines.index(test) + 1] == shlex.split(
            f"python -m tools.shop_quality.junit_gate --root /tmp --pattern {report}"
        )


def test_web_routes_run_in_ci():
    assert "npm --prefix apps/web run test:unit" in commands("web")
    scripts = json.loads((ROOT / "apps/web/package.json").read_text())["scripts"]
    assert "unit/agent-transport.test.mjs" in shlex.split(scripts["test:unit"])


def test_checkout_has_all_release_inputs():
    from tools.shop_quality.m60_release import missing_inputs

    assert missing_inputs(ROOT) == []


def test_missing_guide_fails(tmp_path):
    from tools.shop_quality.m60_release import missing_inputs

    assert sorted(missing_inputs(tmp_path)) == sorted(FILES + EXPERIMENTS)
    for path in FILES:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
    for path in EXPERIMENTS:
        (tmp_path / path).mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs/m512-release.md").unlink()
    assert missing_inputs(tmp_path) == ["docs/m512-release.md"]


def test_archive_rejects_altered_dev_summary(tmp_path):
    from experiments.m5116 import study
    from tools.shop_quality.m512 import pairs

    folder = tmp_path / "dev"
    folder.mkdir()
    lock = study.protocol("dev")
    result = dict(
        status="clarify",
        arm="adaptive",
        selected=[],
        published=[],
        calls=[],
        model=0,
        tokens=0,
        facts=[],
        route="clarify",
    )
    rows = [
        dict(case=i, rows=[dict(arm=a, rankings=[], result=result) for a in arms])
        for i, _, _, arms in study.jobs(study.suite("dev"))
    ]
    (folder / "lock.json").write_text(json.dumps(lock))
    (folder / "rows.jsonl").write_text("\n".join(map(json.dumps, rows)))
    summary = folder / "summary.json"
    summary.write_text(json.dumps(study.audit(rows, lock)))
    assert pairs(tmp_path, "dev")["passed"] == {"legacy": 3, "current": 3}
    summary.write_text("{}")
    with pytest.raises(ValueError):
        pairs(tmp_path, "dev")


def test_evaluation_suites_are_disjoint_and_reported():
    (run,) = (c for c in commands("agent") if "evaluation.xml" in c)
    assert "--network none --read-only" in run
    args = shlex.split(run.replace("\\\n", " "))
    script = args[args.index("-ec") + 1]
    lines = [shlex.split(line) for line in script.splitlines() if line.strip()]
    reports = {
        "evaluation": ["evaluation", "--ignore=evaluation/test_m58_evaluate.py"],
        "planner": ["services/policy_planner/tests"],
        **{s: ["experiments/" + s] for s in ("m55", "m56", "m57")},
    }
    tests = [line for line in lines if line[:3] == ["python", "-m", "pytest"]]
    assert len(tests) == len(reports)
    for report, paths in reports.items():
        (test,) = (t for t in tests if f"--junitxml=/tmp/{report}.xml" in t)
        assert test[test.index(f"--junitxml=/tmp/{report}.xml") + 1:] == paths
        assert lines[lines.index(test) + 1] == shlex.split(
            f"python -m tools.shop_quality.junit_gate --root /tmp --pattern {report}.xml"
        )
