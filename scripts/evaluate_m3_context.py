"""Offline A/B/C packaging experiment. No provider, DB or semantic judgment."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/agent"))
from shop_agent_stack import context


def replay():
    # Each synthetic scenario starts with an order switch, then topic drift.
    # Report what survives in the payload, never count this as model accuracy.
    rows = []
    for length in (1, 3, 5, 8, 9):
        for verbosity in (80, 340, 1250):
            task = context.empty()
            history = []
            for order_id in (101, 202):
                phrase = "订单 " + str(order_id)
                task = context.update(task, {"action":"update","facts":{"order_reference": phrase}},
                                      phrase, "r" + str(order_id))
                task = context.observe_order(task, order_id)
                history.extend([{"role":"user","content":"查询" + phrase},
                                {"role":"assistant","content":"已查询，请以实时结果为准。"}])
            for i in range(length - 1):
                history.extend([{"role":"user","content":"再说说售后政策里的第%d项。" % (i+1)},
                                {"role":"assistant","content":("这是一段不含订单编号的合成政策说明。" * 90)[:verbosity]}])
            for strategy in ("history","snapshot","adaptive"):
                msgs, stats = context.build(history[-20:], task, "最后查的那一单呢？", strategy=strategy)
                joined = "".join(m["content"] for m in msgs)
                rows.append({"strategy":strategy,"length":length,"verbosity":verbosity,
                             "current_reference_present":"订单 202" in joined,
                             "old_reference_visible":"订单 101" in joined, **stats})
    result = {}
    for strategy in ("history","snapshot","adaptive"):
        arm = [r for r in rows if r["strategy"] == strategy]
        result[strategy] = {"cases":len(arm), "current_present":sum(r["current_reference_present"] for r in arm),
            "old_visible":sum(r["old_reference_visible"] for r in arm),
            "summarized":sum(r["topic_summary"] for r in arm),
            "mean_estimated_input_tokens": round(sum(r["estimated_tokens"] for r in arm)/len(arm), 1)}
    return {"mode":"synthetic_context_packing","task_accuracy":None,"actual_provider_tokens":None,
            "arms":result,"rows":rows}


if __name__ == "__main__":
    print(json.dumps(replay(),ensure_ascii=False,indent=2))
