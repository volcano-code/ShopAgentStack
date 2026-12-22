import { test, expect, type APIRequestContext, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

const state = process.env.SHOP_E2E_STATE!;
const staff = (JSON.parse(readFileSync(resolve(state, "accounts.json"), "utf8")) as
  { username: string; password: string; role: string }[]).find(a => a.role === "SERVICE")!;

async function business(request: APIRequestContext, side: "portal" | "admin", path: string,
  token = "", data?: unknown, form = false) {
  const response = await request.fetch(`/api/${side}${path}`, {
    method: data === undefined ? "GET" : "POST", headers: { Authorization: token },
    ...(data === undefined ? {} : form ? { form: data as Record<string, string> } : { data }),
  });
  return response.json();
}
async function ok(request: APIRequestContext, side: "portal" | "admin", path: string,
  token = "", data?: unknown, form = false) {
  const body = await business(request, side, path, token, data, form);
  expect(body.code, `business status for ${path}`).toBe(200);
  return body.data;
}
async function customer(request: APIRequestContext) {
  const user = { username: "m13_" + randomUUID().slice(0, 12), password: randomUUID() + "Aa9!" };
  const telephone = "000" + String(Math.floor(Math.random() * 1e8)).padStart(8, "0");
  const authCode = await ok(request, "portal", "/sso/getAuthCode?telephone=" + telephone);
  await ok(request, "portal", "/sso/register", "", { ...user, telephone, authCode }, true);
  const login = await ok(request, "portal", "/sso/login", "", user, true);
  return { ...user, token: login.tokenHead + login.token };
}
async function paidOrder(request: APIRequestContext, token: string): Promise<number> {
  await ok(request, "portal", "/member/address/add", token, {
    name: "Synthetic", phoneNumber: "00000000000", defaultStatus: 0,
    province: "Test", city: "Test", region: "Test", detailAddress: "Isolated M13 fixture",
  });
  const addresses = await ok(request, "portal", "/member/address/list", token);
  // Java must ignore the client-supplied 0.01 and use the authoritative SKU price.
  await ok(request, "portal", "/cart/add", token,
    { productId: 1, productSkuId: 1, quantity: 1, productCategoryId: 1, price: 0.01 });
  const cart = await ok(request, "portal", "/cart/list", token);
  const result = await ok(request, "portal", "/order/generateOrder", token, {
    memberReceiveAddressId: addresses[0].id, payType: 0, cartIds: cart.map((c: { id: number }) => c.id),
  });
  expect(Number(result.order.payAmount)).toBe(49.9);
  await ok(request, "portal", `/shop_agent_stack/orders/${result.order.id}/simulate-payment`, token, {});
  return result.order.id;
}
async function loginUi(page: Page, path: string, user: { username: string; password: string }) {
  await page.goto(path);
  await expect(page).toHaveURL(/\/login/);
  await page.getByLabel("用户名", { exact: true }).fill(user.username);
  await page.getByLabel("密码", { exact: true }).fill(user.password);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page).not.toHaveURL(/\/login/);
}
async function agent(request: APIRequestContext, path: string, token: string, data?: unknown) {
  return request.fetch("/api/agent" + path, {
    method: data === undefined ? "GET" : "POST", headers: { Authorization: token },
    ...(data === undefined ? {} : { data }),
  });
}
async function jsonAgent(request: APIRequestContext, path: string, token: string, data?: unknown) {
  const res = await agent(request, path, token, data);
  expect(res.status(), `agent status for ${path}`).toBe(200);
  return res.json();
}
function receipt(name: string, data: { order_id: number; operation_id: string; case_id?: number }) {
  writeFileSync(resolve(state, "receipts", name + ".json"), JSON.stringify(data), { flag: "wx", mode: 0o600 });
}

// These are deterministic orchestration tests, not measurements of model reasoning quality.
test("M13 browser confirmation to staff refund and replay", async ({ page, request, browser }) => {
  const user = await customer(request);
  const oid = await paidOrder(request, user.token);
  const reason = "M13隔离退款-" + randomUUID().slice(0, 8);
  const errors: string[] = [];
  page.on("pageerror", e => errors.push(e.name));
  await loginUi(page, "/app/assistant", user);
  await expect(page.getByLabel("选择模型服务")).toHaveValue("fixture");
  await page.getByLabel("发送给购物助手").fill(`申请售后，订单 ${oid}，原因：${reason}`);
  const runResponse = page.waitForResponse(r => r.request().method() === "POST" && /\/api\/agent\/sessions\/[^/]+\/runs$/.test(r.url()));
  await page.getByRole("button", { name: "发送消息", exact: true }).click();
  const agentTrace = (await runResponse).headers()["x-trace-id"];
  await expect(page.getByRole("button", { name: "确认提交售后" })).toBeVisible();
  const sid = await page.evaluate(() => sessionStorage.getItem("shop_agent_stack_session"));
  expect(sid).toBeTruthy();
  const snapshot = await jsonAgent(request, "/sessions/" + sid, user.token);
  const run = snapshot.runs.at(-1);
  expect(run.status).toBe("WAITING_CONFIRMATION");
  const preview = run.events.find((e: { kind: string }) => e.kind === "preview").data;
  expect(Number(preview.amount)).toBe(49.9);
  const before = await ok(request, "portal", "/shop_agent_stack/after-sales", user.token);
  expect(before.filter((s: { order_id: number }) => s.order_id === oid)).toHaveLength(0);
  await page.reload();
  await expect(page.getByRole("button", { name: "确认提交售后" })).toBeVisible();
  await page.getByRole("button", { name: "确认提交售后" }).click();
  await expect(page.locator(".agent-success")).toContainText("售后申请已提交");
  const confirm = { operation_id: preview.id, confirmation_token: preview.confirmationToken };
  const replays = await Promise.all([1, 2].map(() => jsonAgent(request, `/runs/${run.id}/confirm`, user.token, confirm)));
  expect(replays.map(r => r.status)).toEqual(["COMPLETED", "COMPLETED"]);
  const sales = await ok(request, "portal", "/shop_agent_stack/after-sales", user.token);
  const matches = sales.filter((s: { order_id: number }) => s.order_id === oid);
  expect(matches).toHaveLength(1);
  const cid = matches[0].id as number;
  const full = await jsonAgent(request, `/runs/${run.id}`, user.token);
  const cursor = full.events[1].id;
  const stream = await (await agent(request, `/runs/${run.id}/events?after=${cursor}`, user.token)).text();
  const ids = [...stream.matchAll(/^id: (\d+)/gm)].map(m => Number(m[1]));
  expect(ids.length).toBeGreaterThan(0);
  expect(ids.every(id => id > cursor)).toBe(true);
  expect(new Set(ids).size).toBe(ids.length);
  const context = await browser.newContext({ baseURL: process.env.SHOP_E2E_URL });
  try {
    const staffPage = await context.newPage();
    staffPage.on("pageerror", e => errors.push(e.name));
    await loginUi(staffPage, "/service", staff);
    await staffPage.getByRole("button").filter({ has: staffPage.getByRole("heading", { name: reason }) }).click();
    await staffPage.getByRole("button", { name: "领取并人工处理" }).click();
    await staffPage.getByLabel("审核说明").fill("隔离测试：已人工核对，仅模拟退款。");
    const approvalResponse = staffPage.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/after-sales/${cid}/decision`));
    await staffPage.getByRole("button", { name: "通过并模拟退款" }).click();
    const approvalTrace = (await approvalResponse).headers()["x-trace-id"];
    if (process.env.SHOP_E2E_TRACING === "true") {
      expect(agentTrace).toMatch(/^[0-9a-f]{32}$/);
      expect(approvalTrace).toMatch(/^[0-9a-f]{32}$/);
      expect(agentTrace).not.toBe(approvalTrace); // Human approval is a separate request, not invented causality.
      writeFileSync(resolve(state, "receipts", "traces.json"), JSON.stringify({ agent: agentTrace, approval: approvalTrace }), { flag: "wx", mode: 0o600 });
    }
    await expect(staffPage.getByRole("dialog").getByText("模拟退款完成", { exact: true })).toBeVisible({ timeout: 60_000 });
    await staffPage.screenshot({ path: resolve(state, "artifacts", "staff-refunded.png"), fullPage: true });
    const login = await ok(request, "admin", "/admin/login", "", { username: staff.username, password: staff.password });
    const token = login.tokenHead + login.token;
    const check = await ok(request, "admin", `/shop_agent_stack/after-sales/${cid}/refund-check`, token);
    expect(check.reconciliation).toBe("CONSISTENT");
    expect(check.job_status).toBe("DONE");
    expect(Number(check.refund_events)).toBe(1);
    const duplicate = await business(request, "admin", `/shop_agent_stack/after-sales/${cid}/decision`, token, { approved: true, note: "duplicate" });
    expect(duplicate.code).not.toBe(200);
    const denied = await business(request, "admin", "/shop_agent_stack/refunds/monitor", user.token);
    expect([401, 403]).toContain(denied.code);
    expect(denied.data?.rows).toBeUndefined();
  } finally { await context.close(); }
  await page.goto("/app/after-sales");
  await page.getByRole("button").filter({ has: page.getByRole("heading", { name: reason }) }).click();
  await expect(page.getByRole("dialog").getByText("模拟退款完成", { exact: true })).toBeVisible();
  await page.screenshot({ path: resolve(state, "artifacts", "customer-refunded.png"), fullPage: true });
  expect(errors).toEqual([]);
  receipt("refunded", { order_id: oid, operation_id: preview.id, case_id: cid });
});

test("M13 forged confirmation and cancellation write nothing", async ({ request }) => {
  const owner = await customer(request), stranger = await customer(request);
  const oid = await paidOrder(request, owner.token);
  const session = await jsonAgent(request, "/sessions", owner.token, {});
  const run = await jsonAgent(request, `/sessions/${session.id}/runs`, owner.token, {
    provider: "fixture", request_id: randomUUID(), message: `申请售后，订单 ${oid}，原因：M13取消测试`,
  });
  await expect.poll(async () => (await jsonAgent(request, `/runs/${run.id}`, owner.token)).status).toBe("WAITING_CONFIRMATION");
  const current = await jsonAgent(request, `/runs/${run.id}`, owner.token);
  const preview = current.events.find((e: { kind: string }) => e.kind === "preview").data;
  for (const path of [`/sessions/${session.id}`, `/runs/${run.id}`, `/runs/${run.id}/events`]) {
    expect((await agent(request, path, stranger.token)).status()).toBe(404);
  }
  expect((await agent(request, `/runs/${run.id}/confirm`, stranger.token, {
    operation_id: preview.id, confirmation_token: preview.confirmationToken,
  })).status()).toBe(404);
  // The Java confirmation boundary must reject a forged token, not just a disabled UI button.
  const bad = await business(request, "portal", `/shop_agent_stack/agent/operations/${preview.id}/confirm`, owner.token,
    { confirmationToken: "incorrect-synthetic-confirmation" });
  expect(bad.code).not.toBe(200);
  const stopped = await jsonAgent(request, `/runs/${run.id}/stop`, owner.token, {});
  expect(stopped.status).toBe("STOPPED");
  const late = await business(request, "portal", `/shop_agent_stack/agent/operations/${preview.id}/confirm`, owner.token,
    { confirmationToken: preview.confirmationToken });
  expect(late.code).not.toBe(200);
  const sales = await ok(request, "portal", "/shop_agent_stack/after-sales", owner.token);
  expect(sales.filter((s: { order_id: number }) => s.order_id === oid)).toHaveLength(0);
  receipt("cancelled", { order_id: oid, operation_id: preview.id });
});

test("M13 unconfigured model cannot silently fall back", async ({ request }) => {
  const user = await customer(request);
  const catalog = await jsonAgent(request, "/providers", user.token);
  const expected = ["fixture"];
  if (process.env.SHOP_E2E_LOCAL_PLANNER === "true") expected.push("local_qwen");
  if (process.env.SHOP_E2E_LOCAL_SHOPPING === "true") expected.push("local_shop");
  const configured = catalog.filter((p: { configured: boolean }) => p.configured);
  expect(configured.map((p: { id: string }) => p.id).sort()).toEqual(expected.sort());
  const session = await jsonAgent(request, "/sessions", user.token, {});
  const res = await agent(request, `/sessions/${session.id}/runs`, user.token, {
    provider: "unknown", request_id: randomUUID(), message: "查询订单",
  });
  expect(res.status()).toBe(503);
  const snapshot = await jsonAgent(request, `/sessions/${session.id}`, user.token);
  expect(snapshot.runs).toHaveLength(0);
});

// Explicit local model acceptance. The ordinary business suite never starts an inference job.
if (process.env.SHOP_E2E_LOCAL_PLANNER === "true") {
  test("M56 local schedule and replay", async ({ page, request }) => {
    const user = await customer(request);
    const post = (path: string, data: unknown) => ok(request, "portal", path, user.token, data);
    const get = (path: string) => ok(request, "portal", path, user.token);
    await post("/member/address/add", {
      name: "Synthetic", phoneNumber: "00000000000", defaultStatus: 0,
      province: "Test", city: "Test", region: "Test", detailAddress: "Fixture",
    });
    const sku = (await get("/product/detail/10007")).skuStockList[0];
    await post("/cart/add", { productId: 10007, productSkuId: sku.id, productSkuCode: sku.skuCode,
      quantity: 1, price: sku.price });
    const result = await post("/order/generateOrder", {
      memberReceiveAddressId: (await get("/member/address/list"))[0].id,
      payType: 0, cartIds: [(await get("/cart/list"))[0].id],
    });
    await post(`/shop_agent_stack/orders/${result.order.id}/simulate-payment`, {});
    await loginUi(page, "/app/assistant", user);
    await page.goto("/app/assistant");
    await page.getByLabel("选择模型服务").selectOption("local_qwen");
    await page.getByLabel("执行策略").selectOption("plan_execute");
    await page.getByRole("button", { name: "填入示例", exact: true }).click();
    await page.getByRole("button", { name: "发送消息", exact: true }).click();
    await expect(page.locator('.agent-state[data-status="COMPLETED"]')).toBeVisible({ timeout: 60000 });
    await expect(page.locator("body")).toContainText("58.80");
    await page.reload();
    await expect(page.locator("body")).toContainText("本机 Qwen 规划");
    await expect(page.locator("body")).toContainText("300 mL");
    await page.locator("details.agent-process summary").first().click();
    const timeline = page.getByLabel("协作明细");
    await expect(timeline).toContainText("模型计划");
    await expect(timeline).toContainText("已采用远端方案");
    await expect(timeline).toContainText("工具调用 7 次");
    for (const width of [1320, 390]) {
      await page.setViewportSize({ width, height: 1600 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await timeline.screenshot({ path: resolve(state, "artifacts", "timeline-" + width + ".png") });
    }
    expect(await get("/shop_agent_stack/after-sales")).toEqual([]);
  });
}

if (process.env.SHOP_E2E_LOCAL_SHOPPING === "true") {
  test("M58 semantic shopping, replay and clarification", async ({ page, request }) => {
    const user = await customer(request);
    await loginUi(page, "/app/assistant", user);
    await page.goto("/app/assistant");
    const select = () => page.getByLabel("选择模型服务").selectOption("local_shop");
    await select();
    const send = async (question: string) => {
      await page.locator(".agent-composer textarea").fill(question);
      await page.getByRole("button", { name: "发送消息", exact: true }).click();
    };
    await send("我在家做甜点，需要称重");
    const recall = process.env.SHOP_E2E_PRODUCT_RECALL === "true";
    const route = recall ? "按选购条件核验" : "本机 Qwen 选购";
    await expect(page.locator(".agent-state").last()).toContainText(route);
    await expect(page.locator("body")).toContainText("厨房电子秤");
    await page.reload();
    await expect(page.locator("body")).toContainText("厨房电子秤");
    await select();
    if (recall) {
      await send("找个装戒指和耳钉的盘子");
      await expect(page.locator(".agent-state").last()).toContainText("商品语义召回");
      await expect(page.locator(".agent-text").last()).toContainText("绒面首饰盘");
    }
    await send("找一台家用扫地机");
    await expect(page.locator("body")).toContainText("这次没有足够依据");
    await expect(page.locator(".agent-state").last()).toContainText("需要补充选购条件");
    await send("比较无线鼠标和键盘");
    await expect(page.locator("body")).toContainText("标价最低的是");
    for (const width of [1320, 390]) {
      await page.setViewportSize({ width, height: 880 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    }
    expect(await ok(request, "portal", "/shop_agent_stack/after-sales", user.token)).toEqual([]);
  });
}

// A dedicated, disposable demo only. No business credentials enter the browser trace.
if (process.env.SHOP_E2E_PRODUCT_RECALL === "true") {
  async function shop(page: Page, request: APIRequestContext, registered?: Awaited<ReturnType<typeof customer>>) {
    const user = registered ?? await customer(request);
    await loginUi(page, "/app/assistant", user);
    await page.goto("/app/assistant");
    return async (question: string, expected: string, cards: number) => {
      await page.getByLabel("选择模型服务").selectOption("local_shop");
      const previous = await page.locator(".agent-constraint").count();
      await page.locator(".agent-composer textarea").fill(question);
      await page.getByRole("button", {name:"发送消息", exact:true}).click();
      await expect(page.locator(".agent-constraint")).toHaveCount(previous+1);
      await expect(page.locator(".agent-text").last()).toContainText(expected);
      await expect(page.locator(".agent-product-card")).toHaveCount(cards);
    };
  }

  for (const [title, query, expected, count] of [
    ["匹配色","只要奶油白的金属笔筒","35.00 元",1],
    ["冲突色","只要黑色的金属笔筒","颜色不符合要求",0],
    ["属性缺失","只要黑色的玻璃保鲜盒","颜色无法核实",0],
    ["单价等于上限","金属笔筒每件不超过35元","35.00 元",1],
    ["单价超一分","金属笔筒预算34.99元","超出本轮预算 0.01 元",0],
    ["两件合计超一分","金属笔筒和绒面首饰盘合计不超过79.99元","超出本轮预算 0.01 元",0],
    ["合计等于上限","金属笔筒和绒面首饰盘两件合计80元","合计 80.00 元",2],
    ["比较不发局部卡","比较黑色的金属笔筒和绒面首饰盘","颜色不符合要求",0],
    ["容量换算","容量至少0.5升的不锈钢保温杯","规格 #10003",1],
  ] as const) {
    test("M61 " + title, async ({page,request}) => {
      const send = await shop(page,request);
      await send(query,expected,count);
    });
  }

  // tools.shop_e2e.m62r_sku owns the temporary variants. Each case uses a fresh
  // session so a card or budget from another turn cannot satisfy the assertions.
  if (process.env.SHOP_E2E_M62R_SKU === "true") {
    for (const [title, query, answer, reason, sku, quantity] of [
      ["两件黑色恰好达标", "两件黑色的金属笔筒合计72.02元", "合计 72.02 元", "match_basket", 9041, 2],
      ["两件黑色超一分", "两件黑色的金属笔筒合计72.01元", "超出本轮预算 0.01 元", "over_budget_total", 0, 2],
      ["黑色不能借白色库存", "三件黑色的金属笔筒", "库存不足", "conflict_stock", 0, 3],
      ["锁定后售罄", "只要红色的金属笔筒", "库存不足", "conflict_stock", 0, 1],
      ["不得沿用商品材质", "只要黑色的金属笔筒，材质必须是钢", "材质无法核实", "unknown_material", 0, 1],
      ["可售的较低价规格", "金属笔筒每件不超过31.50元", "标价 31.50 元", "match_basket", 9042, 1],
      ["最低可售价超一分", "金属笔筒每件不超过31.49元", "超出本轮预算 0.01 元", "over_budget_price", 0, 1],
    ] as const) {
      test("M62R " + title, async ({ page, request }) => {
        const owner = JSON.parse(readFileSync(resolve(state, "owner.json"), "utf8"));
        expect(state).toBe(resolve(owner.root, ".local/m62r-demo"));
        expect(owner.options).toMatchObject({ fixture: true, seed_import: true, product_recall: true, model_network: false });
        expect(process.env.SHOP_E2E_URL).toBe("http://127.0.0.1:" + owner.options.port);
        const user = await customer(request);
        const send = await shop(page, request, user);
        await send(query, answer, sku ? 1 : 0);
        const sid = await page.evaluate(() => sessionStorage.getItem("shop_agent_stack_session"));
        expect(sid).toBeTruthy();
        const session = await jsonAgent(request, "/sessions/" + sid, user.token);
        const run = session.runs.at(-1);
        expect(run.status).toBe("COMPLETED");
        const events = (kind: string) => run.events.filter((e: { kind: string }) => e.kind === kind)
          .map((e: { data: Record<string, unknown> }) => e.data) as Record<string, unknown>[];
        expect(events("constraint_check")).toMatchObject([{ reason_code: reason, references: ["G10043"] }]);
        const reads = events("tool").filter(e => e.status === "completed").map(e => e.name);
        expect(reads).toContain("get_product");
        expect(reads.length).toBeLessThanOrEqual(5);
        expect(reads.every(name => name === "search_products" || name === "get_product")).toBe(true);
        if (!sku) {
          expect(events("product_sources")).toEqual([]);
          if (reason === "over_budget_total") {
            expect(events("budget_check")).toMatchObject([{
              cap: "72.01", total: "72.02", excess: "0.01",
              items: [{ evidence_id: "G10043", price: "36.01", quantity }],
            }]);
          } else if (reason === "over_budget_price") {
            expect(events("budget_check")).toMatchObject([{
              cap: "31.49", items: [{ evidence_id: "G10043", price: "31.50", excess: "0.01" }],
            }]);
          }
          return;
        }
        const price = sku === 9041 ? "36.01" : "31.50";
        const card = page.locator(".agent-product-card");
        await expect(card).toHaveAttribute("href", "/app?product=10043");
        await expect(card).toContainText("已核验规格 #" + sku);
        await expect(card.locator("strong")).toContainText(price);
        await expect(page.locator(".agent-text").last()).toContainText(
          "规格 #" + sku + " 标价 " + price + " 元 × " + quantity + " 件");
        // Assert the actual Java detail, including reserved stock and the original SPU price.
        expect(events("product_sources")).toMatchObject([{
          selection: [{ evidence_id: "G10043", sku_id: sku, quantity }],
          products: [{ id: 10043, evidence_id: "G10043", price: 35, skus: [
            { id: 9041, price: 36.01, available_stock: 2, sp_data: expect.stringContaining("黑色") },
            { id: 9042, price: 31.5, available_stock: 1, sp_data: expect.stringContaining("白色") },
            { id: 9043, price: 29.99, available_stock: 0, sp_data: expect.stringContaining("红色") },
            { id: 10043, price: 35, available_stock: 180, sp_data: expect.stringContaining("奶油白") },
          ] }],
        }]);
      });
    }
  }

  test("M61 改口重新回读，刷新只回放", async ({page,request}) => {
    const send = await shop(page,request);
    await send("只要黑色的金属笔筒","颜色不符合要求",0);
    await send("改成奶油白","35.00 元",1);
    const replies = await page.locator(".agent-text").allTextContents();
    const writes: string[] = [];
    page.on("request", r => { if (r.method()==="POST" && r.url().includes("/runs")) writes.push("run"); });
    await page.reload();
    await expect(page.locator(".agent-constraint")).toHaveText(["商品条件冲突","已核对所选规格、库存和标价"]);
    await expect(page.locator(".agent-text")).toHaveText(replies);
    await expect(page.locator(".agent-product-card")).toHaveCount(1);
    expect(writes).toEqual([]);
  });

  for (const action of ["STOCK","STATUS"] as const) {
    test("M61 " + (action==="STOCK" ? "目标规格售罄" : "索引未更新时下架"), async ({page,request}) => {
      const owner = JSON.parse(readFileSync(resolve(state,"owner.json"),"utf8"));
      expect(owner.options.fixture && owner.options.seed_import && owner.options.product_recall).toBe(true);
      expect(process.env.SHOP_E2E_URL).toBe("http://127.0.0.1:"+owner.options.port);
      const {username,password} = JSON.parse(readFileSync(resolve(state,"accounts.json"),"utf8"))
        .find((a:{role:string}) => a.role==="ADMIN");
      const login = await ok(request,"admin","/admin/login","",{username,password});
      const token=login.tokenHead+login.token;
      const product = action==="STOCK" ? 10043 : 10025;
      const path="/shop_agent_stack/catalog/"+product;
      const read=()=>ok(request,"admin",path,token);
      const original=await read();
      expect(original.publish_status).toBe(1);
      const item=original.skus[0];
      expect(item.id).toBe(product);
      expect(item.lock_stock).toBe(0);
      const before=action==="STOCK" ? item.stock : 1;
      expect(before).toBeGreaterThan(0);
      const change=(expected:number,value:number)=>ok(request,"admin",path+"/changes",token,{
        requestId:randomUUID(),action,expected,value,skuId:action==="STOCK"?item.id:null,reason:"M61 isolated catalog fixture"
      });
      const send=await shop(page,request);
      await change(before,action==="STOCK"?-before:0);
      try {
        if (action==="STOCK") await send("只要奶油白的金属笔筒","库存不足",0);
        else {
          await send("找个装戒指和耳钉的盘子，预算45元","未能核实指定商品",0);
          await expect(page.locator(".agent-state").last()).toContainText("商品语义召回");
        }
      } finally {
        await change(0,before);
        const restored=await read();
        expect(restored.publish_status).toBe(1);
        expect(restored.skus[0].stock).toBe(item.stock);
      }
    });
  }
}

// Opt in only on the disposable M63 demo. The UI drives every turn, and the
// persisted run log independently checks that replay submitted nothing.
if (process.env.SHOP_E2E_M63 === "true") {
  test("M63 预算改口、暂停恢复、刷新回放和任务取消", async ({ page, request }) => {
    const owner = JSON.parse(readFileSync(resolve(state, "owner.json"), "utf8"));
    expect(state).toBe(resolve(owner.root, ".local/m63-demo"));
    expect(owner.options).toMatchObject({ fixture: true, seed_import: true, product_recall: true, model_network: false });
    expect(process.env.SHOP_E2E_URL).toBe("http://127.0.0.1:" + owner.options.port);
    const user = await customer(request);
    await loginUi(page, "/app/assistant", user);
    await page.goto("/app/assistant");
    const writes: string[] = [];
    page.on("request", req => {
      const path = new URL(req.url()).pathname;
      if (path.startsWith("/api/agent/") && req.method() !== "GET")
        writes.push(req.method() + " " + path);
    });
    const turns = page.locator(".agent-turn");
    const messages: string[] = [];
    async function send(message: string, expected: string[], cards: number) {
      await page.getByLabel("选择模型服务").selectOption("local_shop");
      await page.getByLabel("发送给购物助手").fill(message);
      await page.getByRole("button", { name: "发送消息", exact: true }).click();
      messages.push(message);
      await expect(turns).toHaveCount(messages.length);
      const turn = turns.last();
      await expect(turn.locator(".agent-state")).toHaveAttribute("data-status", "COMPLETED", { timeout: 30000 });
      for (const text of expected) await expect(turn.locator(".agent-text")).toContainText(text);
      await expect(turn.locator(".agent-product-card")).toHaveCount(cards);
      return turn;
    }
    const first = await send("我有背包，藏蓝晴雨伞必需，营地灯可选，预算300元", ["228.00"], 2);
    for (const [product, name, price] of [[10066, "晴雨伞", "89.00"], [10080, "营地灯", "139.00"]] as const) {
      const card = first.locator('a.agent-product-card[href="/app?product=' + product + '"]');
      await expect(card).toContainText(name);
      await expect(card.locator("strong")).toContainText(price);
    }
    const sid = await page.evaluate(() => sessionStorage.getItem("shop_agent_stack_session"));
    expect(sid).toBeTruthy();
    async function replay(label: string) {
      const previous = [...writes];
      const replies = await page.locator(".agent-text").allTextContents();
      await page.reload();
      await expect(turns).toHaveCount(messages.length);
      await expect(turns.last().getByLabel("任务进度")).toContainText(label);
      await expect(page.locator(".agent-text")).toHaveText(replies);
      await expect(page.locator(".agent-product-card")).toHaveCount(3);
      expect(writes).toEqual(previous);
    }
    const reduced = await send("预算改为200元", ["舍弃可选", "89.00"], 1);
    await expect(reduced.locator(".agent-product-card")).toHaveAttribute("href", "/app?product=10066");
    await send("两件都必需", ["28.00"], 0);
    const paused = await send("暂停任务", ["已暂停"], 0);
    await expect(paused.getByLabel("任务进度")).toContainText("等待用户");
    await replay("等待用户");
    const resumed = await send("继续任务", ["已恢复", "28.00"], 0);
    await expect(resumed.getByLabel("任务进度")).toContainText("已恢复");
    const cancelled = await send("取消任务", ["已取消"], 0);
    await expect(cancelled.getByLabel("任务进度")).toContainText("已取消");
    await replay("已取消");
    await send("继续任务", ["请重新说明"], 0);
    const session = await jsonAgent(request, "/sessions/" + sid, user.token);
    expect(session.runs.map((run: { input: string }) => run.input)).toEqual(messages);
    for (const run of session.runs) {
      expect(run.provider).toBe("local_shop");
      const states = run.events.filter((e: { kind: string, data: { status: string } }) =>
        e.kind === "state" && !["QUEUED", "RUNNING"].includes(e.data.status));
      expect(states).toMatchObject([{ data: { status: "COMPLETED" } }]);
    }
    expect(writes).toEqual(["POST /api/agent/sessions", ...messages.map(() => "POST /api/agent/sessions/" + sid + "/runs")]);
    expect(await ok(request, "portal", "/shop_agent_stack/after-sales", user.token)).toEqual([]);
  });
}
