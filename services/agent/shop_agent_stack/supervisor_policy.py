"""Only reviewed application guidance. A missing or revoked clause cannot authorize a return."""
from .skills import EvidenceRequirement
from .policy_verification import _matches, _verify

TITLE = "ShopAgentStack 商城售后申请资格说明"
TEXT = "新建售后申请须关联本人已支付的订单；当前业务接受待发货、已发货和已完成状态的订单进入申请校验。"


QUERIES = {"application_title": TITLE, "application_clause": TEXT}


async def lookup(call, retry, *, templates=tuple(QUERIES)):
    gap = {"facts": {}, "evidence": [], "gaps": ["effective_policy"]}
    # Never interpolate text from a remote artifact into a commerce request.
    if len(templates) != 2 or set(templates) != set(QUERIES):
        return gap
    for attempt, template in enumerate(templates):
        try:
            found = await call("search_policies", {"query": QUERIES[template]})
            matches = []
            for hit in found["evidence"]:
                version = hit.get("version")
                if type(version) is not int or version < 1:
                    continue
                rule = EvidenceRequirement("application", TITLE, TEXT, TEXT, version=version)
                if _matches(rule, hit):
                    matches.append((rule, hit))
            if len(matches) == 1:
                rule, hit = matches[0]
                response = await call("get_policy_source", {"policy_id":hit["policy_id"],"version":rule.version})
                evidence = _verify(rule, hit, response["policy"]).source()
                return {"facts":{"application":rule.statement}, "evidence":[evidence], "gaps":[]}
        except (ValueError, KeyError, TypeError, OSError):
            # Do not echo tool errors or keep a stale hit for the next search.
            pass
        if attempt or not retry():
            break
    return gap


async def revalidate(call, evidence):
    """A parallel order or catalogue lookup may outlive the first source check."""
    rule = EvidenceRequirement("application", TITLE, TEXT, TEXT, version=evidence["version"])
    current = await call("get_policy_source", {"policy_id":evidence["policy_id"],"version":rule.version})
    return _verify(rule, evidence, current["policy"]).source()
