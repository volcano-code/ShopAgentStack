"""Bounded multi-clause checks against the actual lexical index and policy verifier.

Use only public example clauses. This cannot measure general-purpose multi-hop recall.
"""
from datetime import date
from itertools import combinations

import pytest
from langchain_core.documents import Document

from shop_agent_stack import knowledge, policy_verification as verify, skills
from shop_agent_stack.supervisor_policy import TITLE, TEXT

ASK = ("不同订单能合并售后吗", "可以只退其中一件吗", "退款金额按标价还是实付")
CASES = [ids for n in (1,2,3) for ids in combinations(range(3), n)]


def document(i, rule, version=1):
    citation = f"P{i}V{version}C1"
    return Document(page_content=rule.text,metadata=dict(
        doc_id=str(i), clause_id=citation, citation_id=citation, policy_id=i, version=version,
        clause_no=1, title=rule.title, content_hash=rule.content_hash, status="PUBLISHED",
        visibility="CUSTOMER", effective_from="2020-01-01",effective_to=None))


def catalogue():
    return [document(i, r) for i,r in enumerate(skills.RULES,1)] + [
        document(4, skills.EvidenceRequirement("application", TITLE, TEXT, TEXT))
    ] + [document(i, skills.EvidenceRequirement("other","配送时效",f"仅限指定地区配送，第{i}项。",""))
         for i in range(5,13)]


@pytest.mark.asyncio
@pytest.mark.parametrize("ids",CASES)
async def test_supported_combinations_have_verified_sources(ids):
    docs = catalogue()
    index = knowledge.LexicalIndex(docs,at=date(2026,12,22))
    reads = []
    async def read(name, args):
        reads.append(name)
        if name == "search_policies":
            return {"retrieval":{"epoch":3}, "evidence":index.search(args["query"], k=5)}
        assert name == "get_policy_source"
        pid = args["policy_id"]
        doc = docs[pid-1]
        return {"policy":dict(id=pid, version=1, title=doc.metadata["title"], status="PUBLISHED",
                              visibility="CUSTOMER", index_status="READY",
                              clauses=[dict(clause_no=1, content=doc.page_content,
                                            content_hash=doc.metadata["content_hash"])])}
    topics = skills.policy_topics("，".join(ASK[i] for i in ids))
    assert topics == tuple(skills.RULES[i].topic for i in ids)
    result = await verify.verify(topics,read,lambda *_:None)
    assert not result.missing_topics and len(result.claims) == len(ids)
    assert reads.count("search_policies") <= 2 and reads.count("get_policy_source") == len(ids)


def test_overlapping_versions_do_not_form_a_valid_join():
    docs = catalogue() + [document(1, skills.RULES[0], version=2)]
    with pytest.raises(ValueError,match="Overlapping"):
        knowledge.LexicalIndex(docs, at=date(2026,12,22))
