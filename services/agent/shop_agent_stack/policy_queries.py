"""Public, version-independent search hints for the read-only policy skill.

Only locally recognized topic keys are accepted. Never concatenate the raw
customer request, identifiers or order details into the follow-up search.
"""
from __future__ import annotations

_HINTS = {
    "cross_order": ("多张订单合并售后", "多订单售后分别办理"),
    "partial_refund": ("单个商品退款", "整单售后申请范围"),
    "refund_basis": ("退款金额按标价还是实付", "核对订单实际支付金额"),
}


def queries_for_topics(topics: tuple[str, ...]) -> tuple[str, ...]:
    """Return first-pass and retry queries in stable topic order."""
    if not topics or not set(topics).issubset(_HINTS):
        raise ValueError("Expected at least one supported policy topic")
    return tuple(" ".join(pair[index] for key, pair in _HINTS.items() if key in topics)
                 for index in (0, 1))
