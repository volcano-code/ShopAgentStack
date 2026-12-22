"""Read-only, host-rendered answers for a narrow set of reviewed rules."""
from dataclasses import dataclass

from .policy_queries import queries_for_topics
from .skills import POLICY_VERIFICATION, RULES, EvidenceRequirement


@dataclass(frozen=True)
class VerifiedEvidence:
    requirement: EvidenceRequirement
    policy_id: int
    citation_id: str

    def source(self):
        rule = self.requirement
        return {"policy_id": self.policy_id, "version": rule.version, "clause_no": rule.clause_no,
                "citation_id": self.citation_id, "title": rule.title, "text": rule.text,
                "content_hash": rule.content_hash}


@dataclass(frozen=True)
class AnswerClaim:
    evidence: VerifiedEvidence

    def render(self):
        # Free text from a model or tool never becomes the rule conclusion.
        return f"{self.evidence.requirement.statement} [{self.evidence.citation_id}]"


@dataclass(frozen=True)
class ValidationResult:
    claims: tuple[AnswerClaim, ...]
    missing_topics: tuple[str, ...]

    def render(self):
        if self.missing_topics or not self.claims:
            return "当前有效政策未能覆盖所有问题，暂时无法确认。请分开提问或联系人工客服核实。"
        return "\n".join(claim.render() for claim in self.claims)


def _matches(rule: EvidenceRequirement, hit: dict) -> bool:
    pid = hit.get("policy_id")
    return (type(pid) is int and pid > 0
            and type(hit.get("version")) is int and hit["version"] == rule.version
            and type(hit.get("clause_no")) is int and hit["clause_no"] == rule.clause_no
            and hit.get("title") == rule.title and hit.get("text") == rule.text
            and hit.get("content_hash") == rule.content_hash
            and hit.get("citation_id") == f"P{pid}V{rule.version}C{rule.clause_no}")


def _verify(rule: EvidenceRequirement, hit: dict, policy: dict) -> VerifiedEvidence:
    # Java assigns IDs during publication. Never derive one from the offline
    # POL-xxx label or accept a version inferred from the user's question.
    pid = hit["policy_id"]
    clauses = [c for c in policy.get("clauses", []) if c.get("clause_no") == rule.clause_no]
    if not (type(policy.get("id")) is int and policy["id"] == pid
            and type(policy.get("version")) is int and policy["version"] == rule.version
            and policy.get("title") == rule.title and policy.get("status") == "PUBLISHED"
            and policy.get("visibility") == "CUSTOMER" and policy.get("index_status") == "READY"
            and len(clauses) == 1 and type(clauses[0]["clause_no"]) is int
            and clauses[0].get("content_hash") == rule.content_hash
            and clauses[0].get("content") == rule.text):
        raise ValueError("政策依据发生变化，请重新检索")
    return VerifiedEvidence(rule, pid, hit["citation_id"])


async def verify(topics: tuple[str, ...], call, emit) -> ValidationResult:
    """Two searches total, followed by at most one readback per rule.

    Do not publish partial evidence. A revision between searches or an
    unavailable authority aborts the whole request, including pending actions.
    """
    skill = POLICY_VERIFICATION
    requirements = [r for r in RULES if r.topic in topics]
    if not requirements or len(requirements) != len(topics):
        raise ValueError("暂时无法核对此规则")
    selected = {}
    missing = topics
    epoch = None
    for index in range(skill.max_searches):
        query = queries_for_topics(missing)[0 if not index else -1]
        found = await call("search_policies", {"query": query})
        metadata, hits = found["retrieval"], found["evidence"]
        revision = metadata["epoch"]
        if type(revision) is not int or revision < 0 or (epoch is not None and revision != epoch):
            raise ValueError("检索期间政策目录已变更，请重新查询")
        epoch = revision
        emit("retrieval", {**metadata, "count": len(hits), "supplementary": bool(index)})
        for rule in requirements:
            for hit in hits:
                if not _matches(rule, hit):
                    continue
                previous = selected.setdefault(rule.topic, hit)
                if previous["citation_id"] != hit["citation_id"]:
                    raise ValueError("政策来源不唯一，请联系人工客服核实")
        missing = tuple(r.topic for r in requirements if r.topic not in selected)
        if not missing:
            break
        retry = index + 1 < skill.max_searches
        emit("policy_check", {"attempt": index + 1, "decision": "retry" if retry else "insufficient",
                              "reason": "missing_reviewed_clause",
                              "required_topics": topics, "missing_topics": missing})
    if missing:
        return ValidationResult((), missing)
    claims = []
    for rule in requirements:
        hit = selected[rule.topic]
        source = await call("get_policy_source", {"policy_id": hit["policy_id"], "version": rule.version})
        claims.append(AnswerClaim(_verify(rule, hit, source["policy"])))
    emit("policy_check", {"attempt": index + 1, "decision": "sufficient", "reason": "verified_rule",
                          "required_topics": topics, "missing_topics": ()})
    return ValidationResult(tuple(claims), ())
