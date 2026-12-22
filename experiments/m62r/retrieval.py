"""Offline diagnostics on one retrieved slot. Labels never enter the agent."""

from collections import Counter

from experiments.m62.slate import SEED


def _ids(values):
    if not isinstance(values, list) or len(values) > 5:
        raise ValueError("invalid ranking")
    ids = [SEED.get(name) if isinstance(name, str) else name for name in values]
    if any(type(i) is not int or i not in SEED.values() for i in ids):
        raise ValueError("invalid candidate IDs")
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate candidate IDs")
    return ids


def explain_candidate(row: dict, target_ids: tuple[int, ...]) -> dict:
    """Map seed titles to IDs, then score the ordered authorization separately.

    target_ids are alternatives in this slot. An empty tuple denotes a
    refusal case. Positions are one-based and follow the supplied target order.
    Only the recorded top five are observable, not the complete fusion pool.
    """
    if (
        not isinstance(target_ids, tuple)
        or any(type(i) is not int or i not in SEED.values() for i in target_ids)
        or len(set(target_ids)) != len(target_ids)
    ):
        raise ValueError("invalid target IDs")
    lists = {
        field: _ids(row.get(field)) for field in ("dense", "lexical", "fused", "ranked")
    }
    positions = {
        field: [ids.index(i) + 1 if i in ids else None for i in target_ids]
        for field, ids in lists.items()
    }
    allowed = row.get("allowed")
    if (
        not isinstance(allowed, list)
        or any(type(i) is not int for i in allowed)
        or [i for i in lists["ranked"] if i in allowed] != allowed
    ):
        raise ValueError("invalid authorization")

    covered = len(set(allowed).intersection(target_ids))
    recalled = any(positions["ranked"])
    wrong = bool(allowed) and allowed[0] not in target_ids
    failure = None
    if target_ids and not recalled:
        if any(positions["fused"]):
            failure = "rerank"
        elif any(positions["dense"]) or any(positions["lexical"]):
            failure = "fusion"
        else:
            failure = "recall"
    elif target_ids and not covered:
        failure = "authorization"
    elif wrong:
        failure = "selection" if target_ids else "false_positive"
    return dict(
        positions=positions,
        target_count=len(target_ids),
        authorized_count=covered,
        coverage=covered / len(target_ids) if target_ids else None,
        recall_at_5=recalled,
        top_hit=1 in positions["ranked"],
        failure_stage=failure,
        wrong=wrong,
        rejected=not allowed,
    )


def _rate(count, denominator):
    return dict(
        count=count,
        denominator=denominator,
        rate=count / denominator if denominator else None,
    )


def summarize(rows: list[dict]) -> dict:
    """Aggregate explanations by retrieved slot, with ID-level authorization coverage.

    A valid refusal counts in rejected but not false_reject. A wrong first
    authorized choice includes releasing any product in a refusal slot.
    """
    targets = [row for row in rows if row["target_count"]]
    negatives = [row for row in rows if not row["target_count"]]

    def metric(field, group):
        return _rate(sum(row[field] for row in group), len(group))

    failures = Counter(row["failure_stage"] for row in rows if row["failure_stage"])
    return dict(
        total=len(rows),
        targets=len(targets),
        recall_at_5=metric("recall_at_5", targets),
        top_hit=metric("top_hit", targets),
        coverage=_rate(
            sum(row["authorized_count"] for row in targets),
            sum(row["target_count"] for row in targets),
        ),
        wrong=metric("wrong", rows),
        rejected=metric("rejected", rows),
        false_reject=metric("rejected", targets),
        false_positive=metric("wrong", negatives),
        failure_stages=dict(sorted(failures.items())),
    )
