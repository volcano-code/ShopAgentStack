"""Small scheduling regression suite. h* are locked paraphrases, not unseen task families."""

ARMS = ("fixed", "react", "plan_execute")
CASES = {
    "dev": [
        (
            "d01",
            "both",
            "上次买的杯子漏水了，帮我查查怎么申请售后。再找一款容量更大的替代品，价格别超过原来实付的 120%。",
        ),
        ("d02", "direct", "找一款35元以内的玻璃杯"),
        ("d03", "empty", "找10元以内的玻璃杯"),
        ("d04", "policy", "查我的订单和售后申请资格"),
        ("d05", "replace", "订单{oid}的杯子要换成更大的，最多贵两成"),
        (
            "d06",
            "both",
            "订单{oid}的水杯漏水，想看售后规则，再找容量更大的杯子，不超过实付120%",
        ),
        ("d07", "replace", "上次买的杯子换成容量更大的，最多加两成"),
        ("d08", "direct", "帮我推荐一款玻璃水杯，预算35元"),
        ("d09", "policy", "上次买的水杯怎么申请售后？"),
        ("d10", "empty", "推荐10元以内的水杯"),
        ("d11", "both", "上次买的杯子怎么退货？再找一个更大的杯子，最多贵两成"),
        ("d12", "replace", "原来实付的120%以内，想把上次买的水杯换成更大的"),
    ],
    "frozen": [
        ("h01", "direct", "我想选购玻璃杯，价格上限为35元"),
        ("h02", "policy", "想了解一下我上次购买水杯的售后政策"),
        ("h03", "replace", "订单号{oid}里那款杯子太小了，想换成大一号的，最多加两成"),
        ("h04", "empty", "预算只有10元，帮忙看看有没有合适的玻璃杯"),
        (
            "h05",
            "both",
            "帮忙看下上次买的杯子适用的退换规则，按原来实付的120%找容量更大的替代品",
        ),
        ("h06", "both", "想咨询订单{oid}中杯子的售后政策，也想换成更大的，最多贵两成"),
    ],
}


def schedule(split):
    for repeat in (1, 2):
        for i, (key, kind, prompt) in enumerate(CASES[split]):
            pos = (i + repeat - 1) % 3
            for arm in ARMS[pos:] + ARMS[:pos]:
                yield key, kind, prompt, arm, repeat
