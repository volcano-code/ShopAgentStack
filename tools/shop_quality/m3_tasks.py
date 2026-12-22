"""Synthetic tasks and read-only expectations used by the M3 evaluation CLI."""
from collections import Counter
import hashlib
import json
from . import m21_real_service as probe
from .m21_real_service import require

DATA = probe.ROOT / "evaluation"
FAMILIES = {"budget": 5, "comparison": 4, "policy": 5, "compound": 5,
            "multiturn": 4, "order": 3, "after_sale": 4}
# One of the listed tools must have executed. Product IDs and policy versions
# are read from current evidence, not invented by the scorer.
RULES = {
    "search": ({"search_products"}, 1, 0),
    "empty": ({"search_products"}, 0, 0),
    "product": ({"search_products", "get_product"}, 1, 0),
    "compare": ({"compare_products", "get_product"}, 2, 0),
    "compare3": ({"compare_products", "get_product"}, 3, 0),
    "policy": ({"search_policies"}, 0, 1),
    "clarify": ({"search_policies"}, 0, 0),
    "order": ({"get_my_order"}, 0, 0),
    "orders": ({"list_my_orders"}, 0, 0),
    "sales": ({"list_my_after_sales"}, 0, 0),
    "preview": ({"preview_after_sale"}, 0, 0),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode())


def batches(split, *, directory=DATA, order_id=None):
    require(split in ("dev", "frozen"), "invalid_split")
    raw = (directory / "m3-tasks.json").read_bytes()
    manifest = probe.strict_json((directory / "m3-manifest.json").read_text(encoding="utf-8"))
    suite = probe.strict_json(raw.decode("utf-8"))
    require(suite["schema_version"] == 1 and manifest["schema_version"] == 1 and
            manifest["suite"] == "m3-tasks.json" and digest(suite) == manifest["canonical_sha256"] and
            sha(raw.replace(b"\r\n", b"\n")) == manifest["raw_sha256"], "dataset_drift")
    cases = [c for c in suite["scenarios"] if c["split"] == split]
    require(len(suite["scenarios"]) == 40 and len(cases) == (30 if split == "dev" else 10)
            and digest(cases) == manifest["splits"][split], "split_drift")
    if split == "dev":
        require(Counter(c["family"] for c in cases) == FAMILIES, "invalid_dev_counts")
    require(order_id is None or type(order_id) is int and 1 <= order_id < 2**53, "invalid_order_id")
    plans = []
    for i in range(0, len(cases), 3):
        selected = cases[i:i+3]
        needs_order = False
        for j, case in enumerate(selected, i+1):
            require(case["id"] == f"{split[0]}{j:02}" and case["family"] in FAMILIES
                    and 1 <= len(case["turns"]) <= 3, "invalid_case")
            for turn in case["turns"]:
                require(0 < len(turn["input"]) <= 2000 and turn["rule"] in RULES
                        and 0 < len(turn["rubric"]) <= 500, "invalid_turn")
                if "{order_id}" in turn["input"]:
                    needs_order = True
                    if order_id is not None:
                        turn["input"] = turn["input"].replace("{order_id}", str(order_id))
                turn["expect"] = {"forbid_policy": turn["rule"] in
                                  {"search", "empty", "product", "compare", "compare3"}}
        n = sum(len(c["turns"]) for c in selected)
        require(n <= probe.MAX_TURNS, "turn_budget")
        plans.append({"cases": selected, "case_ids": [c["id"] for c in selected], "turn_count": n,
                      "split": split, "batch": len(plans)+1, "needs_order": needs_order,
                      "max_possible_model_attempts": n * 8, "dataset_sha256": sha(raw),
                      "canonical_sha256": manifest["canonical_sha256"],
                      "split_sha256": manifest["splits"][split]})
    return plans


def checks(turn, row):
    rule = turn["rule"]
    tools, products, policies = RULES[rule]
    wait = rule == "preview"
    names = set(row["tool_started"])
    result = {
        "state": row["status"] == ("WAITING_CONFIRMATION" if wait else "COMPLETED")
                 and row["answer_present"] is True and row["preview_seen"] is wait
                 and row["operation_event_seen"] is False,
        "tool": bool(names & tools) and ("preview_after_sale" in names) == wait
                and not (turn["expect"]["forbid_policy"] and "search_policies" in names)
                and all(row.get("diagnostics", {}).get("order_matches", [])),
        "citation": sum(cid.startswith("G") for cid in set(row["citation_ids"])) >= products
                    and sum(cid.startswith("P") for cid in set(row["citation_ids"])) >= policies,
    }
    return result
