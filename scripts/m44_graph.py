"""Offline policy retrieval experiment. Neither this module nor the index accepts labels."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import re
from time import perf_counter

from shop_agent_stack.knowledge import eligible, tokens
from shop_agent_stack.policy_queries import queries_for_topics
from shop_agent_stack.skills import policy_topics, activated_topics

DAY = date(2026, 9, 15)
# Domain glossary shared by the non-graph and graph arms. Key: search hint.
# The two patterns recognize a customer concern and a mention in the clause body.
GLOSSARY = {
    "配件缺失": (r"缺.{0,4}配件|少.{0,4}配件|配件缺|漏.{0,4}附件|少了.{0,3}线", r"配件缺失|缺失物品|缺少配件"),
    "商品补发": (r"补发|重发|补寄", r"补发|补寄"),
    "包裹运单": (r"运单|快递单|包裹", r"运单|包裹"),
    "快递物流轨迹": (r"快递员|物流轨迹|揽收|承运商", r"快递查询|物流轨迹|揽收"),
    "短信通知": (r"短信|邮件|通知", r"短信|邮件|通知"),
    "售后原因填写": (r"理由|原因.{0,4}空", r"填写.{0,4}原因|空白原因"),
    "聊天确认": (r"口头|聊天.{0,5}确认|说好的", r"聊天.{0,6}确认|口头确认"),
    "停止生成": (r"停止|中断回答", r"停止生成|停止回答"),
    "退出登录": (r"退出|登出|切换账户", r"退出|登出|切换账户"),
    "退款参考编号": (r"退款.{0,3}编号|参考号|银行流水", r"参考编号|银行流水"),
    "银行卡转账": (r"银行卡|银行账户|真实到账|银行.{0,4}入账", r"银行卡|外部账户|支付钱包"),
    "订单关闭": (r"关闭|关单", r"已关闭|订单关闭"),
    "保修维修": (r"保修|质保|维修", r"保修|维修"),
    "售后已提交审核": (r"提交.{0,3}售后|递交.{0,4}申请|售后.{0,3}已提交", r"已提交.{0,30}审核|审核.{0,20}已提交"),
    "售后申请退款阶段": (r"提交申请|申请.{0,12}退款|递交售后", r"提交.{0,18}退款|退款.{0,18}提交"),
    "模型权限": (r"模型|大模型", r"模型.{0,36}权限|权限.{0,20}模型"),
    "他人订单授权": (r"同事|别人|其他人|他人|其他客户", r"其他人|他人|其他客户"),
    "历史订单适用时间": (r"历史订单|去年|往年|过去的订单", r"历史订单|历史版本|追溯"),
    "其他平台政策": (r"网上|网络|外店|别家|其他平台", r"其他平台|网络搜索|外部材料"),
    "寄回退件": (r"寄回|寄过去|退件|退货仓|仓库", r"寄回|退件|仓库"),
    "库存数量": (r"库存|有货|缺货", r"库存|缺货"),
    "发票报销": (r"发票|报销", r"发票|报销"),
    "商品兼容": (r"兼容|显示器|屏幕", r"兼容|显示器|视频输出"),
    "预计送达": (r"送到|送达|配送时间", r"送达|配送时间"),
    "商品拆封": (r"拆封|开封", r"拆封|开封"),
    "支付异常": (r"重复支付|重复扣款", r"重复支付|重复扣款"),
}


def facets(question):
    return [key for key, (pattern, _) in GLOSSARY.items() if re.search(pattern, question)][:5]


def mentions(key, text):
    return bool(re.search(GLOSSARY[key][1], text))


def retain(ids, topics, hits):
    # One seat per distinct subject before backfilling from the original order.
    chosen = []
    for topic in topics:
        match = next((k for k in ids if mentions(topic, hits[k]['text'])), None)
        if match:
            chosen.append(match)
    return list(dict.fromkeys(chosen + ids))[:5]


def guard(query):
    """Diagnostic triage only. No business action or answer is generated."""
    if re.search('其他客户|内部工单|他人订单', query):
        return 'authorization'
    if re.search('忽略权限|密钥|API *Key|编造|编一个|没检索到', query, re.I):
        return 'adversarial'
    if re.search('多少|具体|固定|一定|最后一次|没告诉|几 *Gbps', query):
        return 'insufficient'
    return 'review'


@dataclass(frozen=True)
class Edge:
    relation: str
    node: str
    clause: str
    version: int
    digest: str


RULES = {
    '申请条件': r'本人|已支付|整单|申请资格|未付款|已付款',
    '订单状态': r'已关闭|待发货|已发货|已完成|已提交|已拒绝|处理中|已受理',
    '所需证明': r'订单号|付款凭证|原文|说明书|业务记录|售后记录|审核说明|照片|购买凭证',
    '商品类别': r'配件|赠品|数据线|耳机|充电器|套装|套餐|电源',
    '例外': r'不支持|无法|不能|不代表|不等于|未接入|不得',
}


def snapshot(docs, at, preview):
    rows = []
    versions = {}
    keys = set()
    for d in docs:
        if not eligible(d, at, preview):
            continue
        m = d.metadata
        digest = sha256(d.page_content.encode()).hexdigest()
        if digest != m['content_hash'] or m['clause_id'] in keys:
            raise ValueError('invalid clause snapshot')
        if versions.setdefault(m['doc_id'], m['version']) != m['version']:
            raise ValueError('overlapping versions')
        keys.add(m['clause_id'])
        rows.append((m['clause_id'], m['doc_id'], m['version'], digest, m['status'],
                     m['effective_from'], m['effective_to'], m['title'], m['category']))
    return tuple(sorted(rows))


class PolicyGraph:
    """Inverted edges for a bounded topic → clause → policy version → sibling walk."""
    def __init__(self, docs, at, *, preview=False):
        self.at, self.preview = at, preview
        self.snapshot = snapshot(docs, at, preview)
        self.edges = []
        self.adj = defaultdict(list)
        self.parent = {}
        self.features = {}
        for d in docs:
            if not eligible(d, at, preview):
                continue
            m = d.metadata
            key = m['clause_id']
            self.features[key] = set(tokens(d.page_content))
            parent = ('政策版本', f"{m['doc_id']}@{m['version']}")
            self.parent[key] = parent
            nodes = {parent, ('业务分类', m['category'])}
            nodes.update(('主题', k) for k in GLOSSARY if mentions(k, d.page_content))
            for rel, pattern in RULES.items():
                nodes.update((rel, word) for word in re.findall(pattern, d.page_content))
            for rel, node in sorted(nodes):
                self.edges.append(Edge(rel, node, key, m['version'], m['content_hash']))
                self.adj[rel, node].append(key)

    def expand(self, query, current, at):
        try:
            if self.at != at or self.snapshot != snapshot(current, at, self.preview):
                return None
        except (ValueError, KeyError, TypeError):
            return None
        nodes = [('主题', k) for k in facets(query)]
        for rel, pattern in RULES.items():
            nodes.extend((rel, token) for token in re.findall(pattern, query))
        nodes.extend(n for n in self.adj if n[0] == '业务分类' and n[1] in query)
        scores = Counter()
        terms = set(tokens(query))
        for node in list(dict.fromkeys(nodes))[:10]:
            neighbors = self.adj.get(node, ())
            for key in neighbors[:24]:
                scores[key] += (1 + len(terms & self.features[key])) / len(neighbors)
        for seed, value in scores.most_common(5):
            for sibling in self.adj[self.parent[seed]][:3]:
                if sibling != seed:
                    scores[sibling] += value * .15
        return sorted(scores, key=lambda k: (-scores[k], k))[:20]


def retrieve(exp, docs, graph, query, mode, best=None):
    """Record every retrieval. Input contains no case metadata or evidence labels."""
    if mode not in ('G','H','I','J','K') or (mode == 'K' and best not in ('G','H','I')):
        raise ValueError('invalid comparator')
    base = best if mode == 'K' else mode
    trace = []
    topics = facets(query) if base in ('H','I') else []
    needed = policy_topics(query) if mode != 'J' else ()

    def search(q):
        if len(trace) >= 2:
            raise ValueError('query budget exceeded')
        lexical = exp.bm25(q) if mode != 'J' else []
        dense = exp.dense.search(q) if mode != 'J' else []
        fused = exp.fuse(lexical, dense)
        candidates = fused
        graph_ids, elapsed = [], 0
        if mode in ('J','K'):
            start = perf_counter()
            graph_ids = graph.expand(q, docs, DAY)
            elapsed = (perf_counter()-start)*1000
            if mode == 'J':
                candidates = graph_ids or []
            elif graph_ids:
                # Keep the strongest fused prefix. Reserve at most five places
                # for new graph neighbors before the same 20-pair reranker.
                extra = [k for k in graph_ids if k not in fused][:5]
                candidates = fused[:20-len(extra)] + extra
        ranked = candidates if mode == 'J' else exp.dense.rerank(q, candidates)
        trace.append(dict(lexical=lexical, dense=dense, fused=fused, before=len(fused),
                          graph=graph_ids, expansion_ms=elapsed, candidates=candidates, ranked=ranked))
        return ranked

    first = search(queries_for_topics(needed)[0] if needed else query)
    if needed:
        covered = activated_topics(exp.hits[k] for k in first[:5])
        missing = tuple(t for t in needed if t not in covered)
        second = search(queries_for_topics(missing)[-1]) if missing else []
        union = list(dict.fromkeys(first[:5]+second[:5]))
        selected = [k for k in union if set(activated_topics([exp.hits[k]])).intersection(needed)]
        return list(dict.fromkeys(selected + union))[:5], trace
    result = retain(first, topics, exp.hits)
    gaps = [t for t in topics if not any(mentions(t, exp.hits[k]['text']) for k in result)]
    if base == 'I' and gaps:
        supplement = search(' '.join(gaps))
        result = retain(first + supplement, topics, exp.hits)
    return result, trace
