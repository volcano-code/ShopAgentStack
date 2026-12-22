import { expect, test, type Page } from "@playwright/test";
import type { AgentRun, RunEvent } from "../src/agentTransport";
import { pagedFixture } from "../test-support/history-fixture";

const product = {
  id: 1, evidence_id: "G1", name: "演示杯", price: 99,
  skus: [{ id: 10, price: 12 }, { id: 11, price: 15 }],
};
const input = "核验组合 G1×2 + G1×1，预算100元，核对售后申请条件";
const settings = { default_provider: "fixture", providers: [
  { id: "fixture", label: "合成演示", configured: true, test: true },
  { id: "local_qwen", label: "本机规划演示", configured: true, test: false },
  { id: "local_shop", label: "本机只读演示", configured: true, test: false },
] };

async function openWorkspace(page: Page, receipts: Omit<RunEvent, "id">[] = []) {
  const posts: object[] = [];
  let review: AgentRun;
  const session = { id: "s", title: "选购水杯" };
  const runs: AgentRun[] = [{
    id: "lookup", provider: "fixture", input: "找水杯", status: "COMPLETED",
    events: [{ id: 1, kind: "product_sources", data: { products: [product] } }],
  }];
  await page.addInitScript(() => {
    sessionStorage.setItem("shop_agent_stack_portal", "synthetic-workspace-test");
    sessionStorage.setItem("shop_agent_stack_session", "s");
  });
  await page.route("**/*", async route => {
    const req = route.request();
    const { hostname, pathname } = new URL(req.url());
    if (hostname !== "127.0.0.1") return route.abort();
    if (!pathname.startsWith("/api/")) return route.continue();
    if (req.method() === "POST") posts.push({ path: pathname, body: req.postDataJSON() });
    if (pathname === "/api/portal/sso/info") return route.fulfill({ json: { code: 200, data: { id: 1, username: "演示访客" } } });
    if (pathname === "/api/agent/settings") return route.fulfill({ json: settings });
    if (pathname === "/api/agent/sessions") return route.fulfill({ json: [session] });
    if (pathname === "/api/agent/sessions/s/history")
      return route.fulfill({ json: pagedFixture("s", session.title, runs, req.url()) });
    if (pathname === "/api/agent/sessions/s/runs" && req.method() === "POST") {
      const { message, provider } = req.postDataJSON();
      review = { id: "review", input: message, provider, status: "RUNNING", events: [] };
      return route.fulfill({ json: review });
    }
    if (pathname === "/api/agent/runs/review/events") {
      const events = [...receipts, { kind: "state", data: { status: "COMPLETED" } }]
        .map((event, i) => ({ ...event, id: i + 1 }));
      runs.push({ ...review, status: "COMPLETED", events });
      return route.fulfill({ contentType: "text/event-stream", body: events.map(e => "data: " + JSON.stringify(e) + "\n\n").join("") });
    }
    return route.abort();
  });
  await page.goto("/app/assistant");
  await expect(page.locator(".agent-product-card")).toContainText("商品依据 G1");
  return posts;
}

test("组合核验提示仅限已开启协作的固定流程，不自动发送", async ({ page }) => {
  const posts = await openWorkspace(page);
  const hint = page.getByText(/先查询商品.*核验组合 G1×2 \+ G2×1，预算100元，核对售后申请条件/);
  const toggle = page.getByRole("switch", { name: "多角色协作" });
  await expect(hint).toHaveCount(0);
  await toggle.click();
  await expect(hint).toBeVisible();
  await expect(hint).toContainText("不下单、不提交售后，未调用真实 AI");
  for (const strategy of ["react", "plan_execute"]) {
    await page.getByLabel("执行策略").selectOption(strategy);
    await expect(hint).toHaveCount(0);
  }
  await page.getByLabel("执行策略").selectOption("fixed");
  await expect(hint).toBeVisible();
  await page.getByLabel("选择模型服务").selectOption("local_qwen");
  await expect(hint).toHaveCount(0);
  await expect(page.getByLabel("发送给购物助手")).toHaveValue("");
  expect(posts).toEqual([]);
});

test("本机只读选购仅提示商品核验，沿用普通请求，按回执显示系统核验", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const branch = "basket_single";
  const posts = await openWorkspace(page, [
    { kind: "supervisor", data: { role: "parent", phase: "plan", branch } },
    { kind: "supervisor", data: { role: "parent", phase: "merged", outcome: "reviewed", branch } },
    { kind: "assistant", data: { text: "可售组合最低合计 24.00 元。" } },
  ]);
  await page.getByLabel("选择模型服务").selectOption("local_shop");
  await expect(page.getByRole("switch", { name: "多角色协作" })).toHaveCount(0);
  await expect(page.getByLabel("执行策略")).toHaveCount(0);
  await expect(page.locator(".agent-notice")).toContainText("核验组合 G1×2 + G2×1，预算100元");
  await expect(page.locator(".agent-notice")).not.toContainText("核对售后申请条件");
  const message = "核验组合 G1×2，预算100元";
  await page.getByLabel("发送给购物助手").fill(message);
  await page.getByLabel("发送消息").click();
  const trace = page.getByLabel("协作轨迹");
  await expect(trace).toContainText("仅系统核验");
  await expect(trace).toContainText("核验完成");
  expect(await page.locator(".agent-messages").evaluate(node => node.clientHeight)).toBeGreaterThanOrEqual(128);
  await expect(trace.locator("li")).toHaveCount(0);
  expect(posts).toEqual([{ path: "/api/agent/sessions/s/runs", body: {
    message, provider: "local_shop", request_id: expect.any(String),
  } }]);
});

for (const second of [10, 11]) test("重复商品按行展示规格，保留只读核验轨迹 · " + second, async ({ page }) => {
  if (second === 10) await page.setViewportSize({ width: 320, height: 640 });
  const step = (role: string, phase: string, fields = {}) => ({
    kind: "supervisor", data: { branch: "basket_on_demand", role, phase, ...fields, raw: "PRIVATE" },
  });
  const tool = (status: string) => ({ kind: "tool", data: { name: "get_policy_source", tool_call_id: "read", status } });
  const posts = await openWorkspace(page, [
    step("parent", "plan"), step("candidate", "started"), step("candidate", "completed"),
    step("budget", "started"), step("budget", "blocked"),
    { kind: "delegation", data: { protocol: "a2a/1.0", state: "fallback", reason: "timeout", raw: "PRIVATE" } },
    tool("started"), tool("failed"), step("parent", "merged", { outcome: "partial", tool_calls: 4, policy_searches: 1 }),
    { kind: "product_sources", data: { products: [product], selection: [
      { evidence_id: "G1", sku_id: 10, quantity: 2 },
      { evidence_id: "G1", sku_id: second, quantity: 1 },
    ] } },
    { kind: "assistant", data: { text: "暂未核实有效的售后申请条件。" } },
  ]);
  await page.getByRole("switch", { name: "多角色协作" }).click();
  await page.getByLabel("发送给购物助手").fill(input);
  await expect(page.getByLabel("发送消息")).toBeInViewport();
  await page.getByLabel("发送消息").click();
  const turn = page.locator('[data-run-id="review"]');
  const trace = turn.getByLabel("协作轨迹");
  await expect(trace).toContainText("按需分工核验");
  await expect(trace).toContainText("部分完成");
  expect(await page.locator(".agent-messages").evaluate(node => node.clientHeight)).toBeGreaterThanOrEqual(128);
  await expect(trace.locator("li")).toHaveText(["规格筛选已完成", "预算核算建议未采用"]);
  const card = turn.locator(".agent-product-card");
  await expect(card).toHaveCount(1);
  await expect(card.locator("strong")).toHaveText(["¥12.00 × 2 件", second === 10 ? "¥12.00 × 1 件" : "¥15.00 × 1 件"]);
  await expect(card.locator("small").filter({ hasText: "已核验规格" })).toHaveText(["已核验规格 #10 · 单价", "已核验规格 #" + second + " · 单价"]);
  await expect(turn.getByRole("button", { name: "确认提交售后" })).toHaveCount(0);
  await turn.locator(".agent-process summary").click();
  const details = turn.getByLabel("协作明细");
  await expect(details).toContainText("已切换到本地方案");
  await expect(details).toContainText("政策检索 1 次");
  await expect(turn.locator(".agent-tool")).toHaveText("× 核对政策原文 · 失败");
  await expect(turn).not.toContainText(/PRIVATE|basket_on_demand/);
  for (const el of [page.locator("html"), page.locator(".supervisor-controls"), page.locator(".agent-messages")])
    expect(await el.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
  await page.reload();
  await expect(page.getByRole("switch", { name: "多角色协作" })).not.toBeChecked();
  await expect(trace).toContainText("按需分工核验");
  await expect(card.locator("strong")).toHaveCount(2);
  expect(posts).toEqual([{ path: "/api/agent/sessions/s/runs", body: {
    message: input, provider: "fixture", supervisor: true, request_id: expect.any(String),
  } }]);
});
