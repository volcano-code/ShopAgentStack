"""Real MCP Streamable HTTP server using the official pinned Python SDK v1 maintenance line."""
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from .observability import timed
from .business import java, BusinessError
from .policy_cache import PublishedPolicyIndexCache
from .policy_catalog_cache import PublishedCatalogSnapshot, same_valid_snapshot

# Only freshly Java-authorized published policy terms; never final answers.
_POLICY_CACHE = PublishedPolicyIndexCache()
_PUBLIC_CATALOG = PublishedCatalogSnapshot()

mcp = FastMCP("ShopAgentStack", stateless_http=True, json_response=True,
              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                  allowed_hosts=["commerce-mcp:8011", "localhost:*", "127.0.0.1:*"], allowed_origins=[]))


async def invoke(ctx: Context, path: str, body=None):
    request = ctx.request_context.request
    execution = request.headers.get("x-shopagentstack-execution", "") if request else ""
    if not execution:
        raise ToolError("缺少短期执行上下文")
    try:
        return await java("/shop_agent_stack/internal/agent" + path, execution=execution, body=body)
    except BusinessError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def list_my_orders(ctx: Context) -> dict:
    """查询当前客户最近二十笔订单，只返回本人数据。"""
    return {"orders": await invoke(ctx, "/orders")}


@mcp.tool()
async def get_my_order(order_id: int, ctx: Context) -> dict:
    """按订单 ID 查询本人订单，含状态及商品，不含地址和联系方式。仅 item_paid_cents 表示已核对的单件实付分，capacity_ml 来自当前匹配规格。缺失时须补问，禁用标价或整单金额代替。"""
    return {"order": await invoke(ctx, f"/orders/{order_id}")}


@mcp.tool()
async def list_my_after_sales(ctx: Context) -> dict:
    """查询当前客户的售后进度。"""
    rows = await invoke(ctx, "/after-sales")
    keys = {"id", "order_id", "status", "amount", "reason", "decision_note"}
    return {"after_sales": [{k: v for k, v in row.items() if k in keys} for row in rows]}


@mcp.tool()
async def preview_after_sale(order_id: int, reason: str, ctx: Context) -> dict:
    """生成整单售后确认预览。此工具不提交申请，必须等待客户在界面确认。"""
    return {"preview": await invoke(ctx, "/preview", {"orderId": order_id, "reason": reason})}


@mcp.tool()
async def get_operation_status(operation_id: str, ctx: Context) -> dict:
    """核对本人业务操作的持久化状态。"""
    from uuid import UUID
    operation_id = str(UUID(operation_id))
    return {"operation": await invoke(ctx, f"/operations/{operation_id}")}


@mcp.tool()
async def submit_after_sale(operation_id: str, ctx: Context) -> dict:
    """消费已经由客户确认的操作。未经确认、过期或他人的操作一律拒绝；重放不重复创建。"""
    from uuid import UUID
    operation_id = str(UUID(operation_id))
    return {"operation": await invoke(ctx, f"/operations/{operation_id}/execute", {})}


@mcp.tool()
@timed("retrieval", "retrieval.search")
async def search_policies(query: str, ctx: Context) -> dict:
    """仅检索退换资格、退款期限、服务责任等当前有效的ShopAgentStack服务政策。商品接口/兼容性/尺寸/材质/养护不是政策，请用 search_products/get_product，不要同时调用本工具。只输入政策问题，不包含姓名、地址或电话。返回条款 citation_id；回答须用 [citation_id] 标注依据。零结果或相近条款不代表资格成立或被拒绝。"""
    import time
    from datetime import date
    from langchain_core.documents import Document
    if not query.strip() or len(query)>500:
        raise ToolError("政策问题须为 1–500 字")
    started=time.monotonic()
    # The customer's execution grant is rechecked by Java on EVERY
    # checkpoint, including a warm cache hit. The fast path never allows
    # stale source access merely because an old revision is still in memory.
    first=await invoke(ctx,"/policies/checkpoint")
    from langchain_core.documents import Document
    from .policy_catalog_cache import checkpoint_identity
    checkpoint_identity(first)  # strict shape, DB time and boundary checks
    epoch=first["epoch"]
    rows=_PUBLIC_CATALOG.read(first)
    fresh=rows is None
    if fresh:
        rows=[]
        after=0
        for _ in range(100):
            page=await invoke(ctx,f"/policies?after={after}")
            if page["epoch"]!=epoch:
                raise ToolError("政策版本在检索中发生变化，请重新查询")
            rows.extend(page["items"])
            next_after=page["next"]
            if not page["more"]:
                break
            if type(next_after) is not int or next_after<=after:
                raise ToolError("政策分页游标无效，请重新查询")
            after=next_after
        else:
            raise ToolError("政策库超出当前检索预算，请联系管理员")
    documents=[]
    for row in rows:
        citation=f"P{row['policy_id']}V{row['version']}C{row['clause_no']}"
        documents.append(Document(page_content=row["content"],metadata={
            "doc_id":str(row["family_id"]),"clause_id":citation,
            "citation_id":citation, "policy_id":row["policy_id"],
            "clause_no":row["clause_no"],"title":row["title"],
            "version":row["version"],"content_hash":row["content_hash"],
            "status":"PUBLISHED","visibility":"CUSTOMER",
            "effective_from":"0001-01-01","effective_to":None}))
    import os
    from pathlib import Path
    import httpx
    from .policy_snapshot import snapshot_digest
    metadata={"method":"BM25","degraded":False}
    # Java is still the authority on EVERY invocation. Reuse only the
    # expensive public BM25 term statistics for an identical versioned
    # *freshly fetched* catalog. Never cache a customer's query/result.
    index, _cache_status = _POLICY_CACHE.get(documents, epoch=epoch, at=date.today())
    hits=index.search(query)
    if os.getenv("SHOP_AGENT_STACK_RETRIEVAL_MODE", "bm25") == "hybrid":
        try:
            digest=snapshot_digest([d.metadata for d in documents])
            async with httpx.AsyncClient(timeout=3.5, trust_env=False) as client:
                response=await client.post("http://retrieval-worker:8020/search",
                    headers={"X-ShopAgentStack-Index":Path("/run/secrets/index_key").read_text().strip()},
                    json={"query":query,"epoch":epoch,"digest":digest})
                response.raise_for_status()
                result=response.json()
            valid={d.metadata["citation_id"]:{"text":d.page_content,**d.metadata} for d in documents}
            ids=result["ids"]
            if result["epoch"]!=epoch or len(ids)>5 or len(ids)!=len(set(ids)) or any(k not in valid for k in ids):
                raise ValueError("Invalid retrieval generation")
            hits=[valid[k] for k in ids]
            metadata={"method":"HYBRID_RRF_RERANK","degraded":False,"index_generation":result.get("index_generation")}
        except (httpx.HTTPError,OSError,ValueError,KeyError,TypeError):
            metadata={"method":"BM25","degraded":True,"reason":"混合检索暂不可用，已使用当前有效政策的关键词检索"}
    latest=await invoke(ctx,"/policies/checkpoint")
    try:
        stable=same_valid_snapshot(first,latest)
    except ValueError:
        stable=False
    if not stable:
        _PUBLIC_CATALOG.clear()
        raise ToolError("政策版本或生效时刻发生变化，请重新查询")
    if fresh:
        # Publishing after the final checkpoint keeps half-fetched policies
        # out of the cache. Old snapshots cannot match the next checkpoint.
        _PUBLIC_CATALOG.publish(first,latest,rows)
    return {"evidence":hits,"retrieval":metadata|{"clauses":len(documents),"epoch":epoch,"elapsed_ms":round((time.monotonic()-started)*1000)}}


@mcp.tool()
async def get_policy_source(policy_id: int, version: int, ctx: Context) -> dict:
    """宿主引用校验：重新读取仍然有效的客户政策，草稿、撤回与旧版本拒绝访问。"""
    return {"policy":await invoke(ctx,f"/policies/{policy_id}?version={version}")}


@mcp.tool()
async def search_products(ctx: Context, query: str = "", category: str = "", min_price: float | None = None, max_price: float | None = None, after: int = 0) -> dict:
    """查询当前上架商品及实时SKU可售库存。query用最多4个空格分隔的短关键词（各词AND，匹配名称/材质规格/用途），不要传整句问话；如'玻璃 杯'。category为可选精确分类名，价格范围为含边界的人民币标价，不是结算报价。每页最多5件，has_more为真可用next_after续查。零结果可简化关键词，不得编造商品。返回的evidence_id用于[G商品ID]引用。"""
    import math
    from .catalog import with_snapshot
    if len(query)>80 or len(query.split())>4 or len(category)>64 or after<0:
        raise ToolError("请使用最多四个短关键词及有效分类查询商品")
    if any(v is not None and (not math.isfinite(v) or v<0 or v>99999999.99) for v in (min_price,max_price)):
        raise ToolError("价格范围不合法")
    result=await invoke(ctx,"/products/search",{"query":query,"category":category,"minPrice":min_price,"maxPrice":max_price,"after":after})
    return {**result,"products":[with_snapshot(p) for p in result["products"]]}


@mcp.tool()
async def get_product(product_id: int, ctx: Context) -> dict:
    """读取当前上架商品的详情、材质规格、注意事项、标价和SKU可售库存。先搜索取得ID，不猜测ID。兼容性、用途、养护问题用商品详情，而非政策检索。图片不是认证或实测证据；标价不是最终结算报价。回答只使用返回事实并标注[G商品ID]。"""
    from .catalog import with_snapshot
    if product_id<=0: raise ToolError("商品编号不合法")
    return {"product":with_snapshot(await invoke(ctx,f"/products/{product_id}"))}


@mcp.tool()
async def compare_products(product_ids: list[int], ctx: Context) -> dict:
    """只比较先前搜索出的2至3个已上架商品ID；逐件读取Java当前商品、SKU库存与标价，返回[G商品ID]证据。无货/下架或ID无效时整体失败，不使用历史缓存。逐件读回非同一数据库事务，最终回答须逐件复核；商品标价不代表最终结算报价。"""
    from .catalog import with_snapshot
    if (type(product_ids) is not list or not 2 <= len(product_ids) <= 3
            or any(type(pid) is not int or pid <= 0 or pid > 2**53-1
                   for pid in product_ids)
            or len(set(product_ids)) != len(product_ids)):
        raise ToolError("请选择2至3个不重复的有效商品ID比较")
    products = []
    for pid in product_ids:
        # The same execution grant is authenticated by Java for EVERY detail.
        # Stop on any missing/unlisted product; no misleading partial table.
        current = await invoke(ctx, f"/products/{pid}")
        if type(current) is not dict or type(current.get("id")) is not int or current["id"] != pid:
            raise ToolError("商品详情与请求编号不一致")
        products.append(with_snapshot(current))
    return {"products": products, "comparison_kind": "sequential_live_product_details",
            "atomic_snapshot": False, "price_kind": "catalog_price_not_checkout_quote",
            "currency": "CNY", "requires_final_product_revalidation": True}


app = mcp.streamable_http_app()
