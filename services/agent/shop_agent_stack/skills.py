"""Versioned, host-selected skills. No model-supplied policy, permissions or code."""
from dataclasses import dataclass
import hashlib
import re
from types import MappingProxyType
import unicodedata


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    version: str
    applies_to: str
    inputs: str
    outputs: str
    allowed_tools: frozenset[str]
    max_calls: int
    max_searches: int
    max_rounds: int
    dependencies: tuple[str, ...] = ()

    def status(self, message):
        return {"message": message, "skill": self.name, "skill_version": self.version,
                "route": "model" if self.max_rounds else "deterministic"}


POLICY_VERIFICATION = Skill(
    "policy_verification", "1.0", "整单、跨单、退款基数规则咨询",
    "本轮问题和待核对的规则主题", "逐条附有效引用的结论或明确的证据缺口",
    frozenset({"search_policies", "get_policy_source"}), 5, 2, 0,
    ("policy_queries", "policy_verification"),
)
PRODUCT_COMPARISON = Skill(
    "product_comparison", "1.0", "比较两至三件商品，不涉及订单和政策咨询",
    "选品问题与已观察的商品编号", "比较结果及每件商品的当前快照，或补充选品条件的请求",
    frozenset({"search_products", "get_product", "compare_products"}), 8, 3, 4,
    ("product_comparison", "catalog.with_snapshot"),
)


# The host projects the dependencies into data. Advisors receive no transport,
# tool calls, searches or model rounds. Dispatch limits belong to the host.
_ADVISORS = MappingProxyType({
    "candidate": Skill(
        "candidate", "1.0", "找出库存足够且总价最低的组合",
        "一至两组 SKU、单价分、库存和各组数量", "按组排列的 SKU 编号或空列表",
        frozenset(), 0, 0, 0, ("basket_review.offers", "product_budget.within_budget"),
    ),
    "budget": Skill(
        "budget", "1.0", "复算所选组合的库存与预算",
        "一至两行 SKU、单价分、库存、数量及可选预算分", "是否缺货或超支及合计分",
        frozenset(), 0, 0, 0, ("basket_review.offers", "product_budget.within_budget"),
    ),
    "policy": Skill(
        "policy", "1.0", "识别同主题政策证据冲突",
        "规则主题、政策编号、版本、条款号和匹配标志", "有冲突的主题列表",
        frozenset(), 0, 0, 0, ("basket_review.inspect_hits", "policy_verification", "supervisor_policy"),
    ),
})
MANIFEST = MappingProxyType({
    POLICY_VERIFICATION.name: POLICY_VERIFICATION,
    PRODUCT_COMPARISON.name: PRODUCT_COMPARISON,
    **_ADVISORS,
})


def specialist(role: str) -> Skill:
    if type(role) is not str or role not in _ADVISORS:
        raise ValueError("unknown_specialist")
    return _ADVISORS[role]


@dataclass(frozen=True)
class EvidenceRequirement:
    topic: str
    title: str
    text: str
    statement: str
    version: int = 1
    clause_no: int = 1

    @property
    def content_hash(self):
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


# The reviewed clause text is shipped in the Agent image. These are predicates
# on live results, never an offline substitute for an unavailable policy.
RULES = (
    EvidenceRequirement(
        "cross_order", "ShopAgentStack 商城多订单售后办理规则",
        "不同订单分别保留商品明细、实付金额和售后记录，不支持将多张订单合并成一张售后申请。",
        "不同订单需分别办理，不能合并成一张售后申请。",
    ),
    EvidenceRequirement(
        "partial_refund", "ShopAgentStack 商城整单售后申请范围指引",
        "当前商城体验环境仅支持整单售后申请，不支持选择订单中的单个商品退款。",
        "当前商城仅支持整单售后，不能只退其中一件商品。",
    ),
    EvidenceRequirement(
        "refund_basis", "ShopAgentStack 商城退款金额核对指引",
        "整单模拟退款金额以订单实际支付金额为准。",
        "整单模拟退款按各订单的实际支付金额计算，不按商品标价计算。",
    ),
)


def activated_topics(hits):
    """Coverage in a ranking only. Online release also requires live readback."""
    present = {(h.get("text"), h.get("content_hash")) for h in hits}
    return tuple(r.topic for r in RULES if (r.text, r.content_hash) in present)


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def policy_topics(text: str, *, shopping: bool = False) -> tuple[str, ...]:
    """Recognise three bounded Chinese policy questions, not general intent."""
    question = _compact(text)
    if not re.search(r"退|售后", question):
        return ()
    topics = []
    if re.search(r"跨单|跨订单|合单|并单|(?:不同|两|多|几|三|[2-9])(?:个|笔|张)?(?:订单|单)", question):
        topics.append("cross_order")
    if re.search(r"部分(?:商品|订单|单品)?退|退.{0,7}(?:一)?部分|单件|单个商品|单品|"
                 r"各(?:自|选|挑|拿)?(?:一|1)(?:件|个|款|样)|(?:一|1)件.{0,4}(?:单独|单独申请)退|"
                 r"(?:只|仅|单独|分开|分拆|单独申请|各挑|各选).{0,8}(?:一件|一个|一样|一款|其中)|"
                 r"(?:单独|分开|拆单|分拆)(?:申请)?退|"
                 r"退(?:掉|回|款|货)?(?:其中|一单中|一单里)?(?:的)?(?:一|1)(?:件|个|样|款)|"
                 r"其中(?:的)?(?:一|1)(?:件|个|样|款)|(?:只能|必须|是否|一定要)整单", question):
        topics.append("partial_refund")
    if shopping:
        # A ratio directly modifying a product search is a shopping cap.
        # Keep every other clause for independent refund questions.
        question = re.sub(
            r"(?:按|以|根据)(?:原来|原|之前)?实付(?:款|金额|价格)?的?[0-9]{1,3}%"
            r"(?=(?:以内)?(?:再)?(?:找|推荐|选购|买|挑选|搜索))", " ", question)
    if re.search(r"标价|原价|吊牌价|实付(?:款)?(?:金额|价格)?(?:算|退|为准|计算|吗)|"
                 r"(?:按|以|根据).{0,6}(?:实付|实际支付|支付金额|成交价|优惠价)|"
                 r"(?:按|以)(?:哪种|什么|哪个|哪个订单的)(?:价格|金额)|"
                 r"(?:退款|退货|退回)(?:的)?(?:金额|价款|费用).{0,6}(?:怎么|如何|依据|算|基数|标准)|"
                 r"(?:如何|怎么).{0,4}(?:算|确定|核对).{0,3}退款", question):
        topics.append("refund_basis")
    return tuple(topics)


def comparison_requested(text: str) -> bool:
    question = _compact(text)
    return bool(re.search(r"对比|比一比|比一下|比较(?:一下|这|那|两|三|[23])|比较.{1,35}(?:和|跟|与|、)|"
                          r"哪个.{0,4}更|哪款.{0,4}更|哪件.{0,4}更|"
                          r"(?:这|那|两|三|[23])(?:款|件|个).{0,15}(?:区别|差异|哪个好|怎么选)", question)
                and not re.search(r"订单|退款|售后|退货|换货|政策|规则|物流|配送", question))


def read_only_request(text: str) -> bool:
    return bool(re.search(r"(?:只|仅)(?:是|想|要)?(?:问|查|咨询|了解|看)|先(?:问|咨询|了解)|"
                          r"(?:不|别|勿|不要|不用|无需|不能|暂不|先不).{0,6}(?:提交|预览|发起|申请|办理|创建|操作)",
                          _compact(text)))


def mixed_question_prompt(text: str) -> str:
    """Name unresolved requests explicitly, keeping the policy skill read-only."""
    extra = []
    if re.search(r"预览|帮我退|帮我申请|帮我办|发起|提交|办理|确认申请", text) and not read_only_request(text):
        extra.append("本次只核对规则，没有生成预览或提交申请。如需申请，请另发订单和原因，在页面核对预览后确认。")
    if re.search(r"查.{0,6}(?:订单|进度|金额)|(?:订单|退款|物流).{0,5}(?:状态|进度|到哪)|能退多少|退多少钱", text):
        extra.append("尚未查询具体订单的金额、进度或状态，请另发本人订单查询。")
    if re.search(r"对比|比较|推荐|规格|容量|材质|库存|尺寸|兼容", text):
        extra.append("商品问题还需要查询当前商品资料，请另发商品名称和要核实的项目。")
    if re.search(r"到账|期限|多久|几天|保修|运费|配送|补发|退件|优惠券", text):
        extra.append("其他服务条款还需单独核实，请分开提问。")
    return "\n".join(extra)
