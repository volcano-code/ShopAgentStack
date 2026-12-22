import {
  test,
  expect,
  type APIRequestContext,
  type Page,
} from "@playwright/test";
import { randomUUID } from "node:crypto";
import type { RunEvent } from "../src/agentTransport";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";

async function business(
  request: APIRequestContext,
  path: string,
  token = "",
  data?: unknown,
  form = false,
) {
  const res = await request.fetch("/api/portal" + path, {
    method: data === undefined ? "GET" : "POST",
    headers: { Authorization: token },
    ...(data === undefined
      ? {}
      : form
        ? { form: data as Record<string, string> }
        : { data }),
  });
  const body = await res.json();
  expect(body.code).toBe(200);
  return body.data;
}
async function customer(request: APIRequestContext) {
  const telephone =
    "000" + String(Math.floor(Math.random() * 1e8)).padStart(8, "0");
  const user = {
    username: "p2ui_" + randomUUID().slice(0, 8),
    password: randomUUID() + "Aa9!",
  };
  const authCode = await business(
    request,
    "/sso/getAuthCode?telephone=" + telephone,
  );
  await business(
    request,
    "/sso/register",
    "",
    { ...user, telephone, authCode },
    true,
  );
  const login = await business(request, "/sso/login", "", user, true);
  return login.tokenHead + login.token;
}
async function paidOrder(request: APIRequestContext, token: string) {
  await business(request, "/member/address/add", token, {
    name: "Synthetic",
    phoneNumber: "00000000000",
    defaultStatus: 0,
    province: "Test",
    city: "Test",
    region: "Test",
    detailAddress: "Fixture",
  });
  const addresses = await business(request, "/member/address/list", token);
  await business(request, "/cart/add", token, {
    productId: 1,
    productSkuId: 1,
    quantity: 1,
    productCategoryId: 1,
  });
  const cart = await business(request, "/cart/list", token);
  const result = await business(request, "/order/generateOrder", token, {
    memberReceiveAddressId: addresses[0].id,
    payType: 0,
    cartIds: cart.map((c: { id: number }) => c.id),
  });
  await business(
    request,
    `/shop_agent_stack/orders/${result.order.id}/simulate-payment`,
    token,
    {},
  );
  return result.order.id as number;
}
async function login(page: Page, bearer: string) {
  await page.goto("/login?next=/app/assistant");
  await page.evaluate(
    (value) => sessionStorage.setItem("shop_agent_stack_portal", value),
    bearer,
  );
  await page.goto("/app/assistant");
  await expect(page.getByLabel("选择模型服务")).toHaveValue("fixture");
}
async function send(page: Page, text: string) {
  await page.getByLabel("发送给购物助手").fill(text);
  await page.getByRole("button", { name: "发送消息", exact: true }).click();
}
async function agent(
  request: APIRequestContext,
  path: string,
  token: string,
  data?: unknown,
) {
  return request.fetch("/api/agent" + path, {
    method: data === undefined ? "GET" : "POST",
    headers: { Authorization: token },
    ...(data === undefined ? {} : { data }),
  });
}

test("P2 browser: real order cards, persisted preview, explicit confirmation, idempotent replay", async ({
  page,
  request,
}) => {
  const bearer = await customer(request),
    oid = await paidOrder(request, bearer);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await login(page, bearer);
  await send(page, "查询我的订单");
  await expect(
    page.locator(".agent-data-card").filter({ hasText: `订单 #${oid}` }),
  ).toBeVisible();
  await expect(page.locator(".agent-state").last()).toContainText(
    "本次回复已完成",
  );
  await send(page, `申请售后，订单 ${oid}，原因：尺寸不合适`);
  await expect(
    page.getByRole("button", { name: "确认提交售后" }),
  ).toBeVisible();
  const sid = await page.evaluate(() =>
    sessionStorage.getItem("shop_agent_stack_session"),
  );
  const snapshot = await (
    await agent(request, "/sessions/" + sid, bearer)
  ).json();
  const run = snapshot.runs.at(-1),
    preview = run.events.find(
      (e: { kind: string }) => e.kind === "preview",
    ).data;
  expect(run.status).toBe("WAITING_CONFIRMATION");
  const before = await business(request, "/shop_agent_stack/after-sales", bearer);
  expect(before.some((c: { order_id: number }) => c.order_id === oid)).toBe(
    false,
  );
  await page.reload();
  await expect(
    page.getByRole("button", { name: "确认提交售后" }),
  ).toBeVisible();
  mkdirSync(resolve("../../.local/screenshots"), { recursive: true });
  await page.screenshot({
    path: resolve("../../.local/screenshots/p2-preview.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "确认提交售后" }).click();
  await expect(page.locator(".agent-success")).toContainText("售后申请已提交");
  const replay = await agent(request, `/runs/${run.id}/confirm`, bearer, {
    operation_id: preview.id,
    confirmation_token: preview.confirmationToken,
  });
  expect(replay.status()).toBe(200);
  const after = await business(request, "/shop_agent_stack/after-sales", bearer);
  expect(
    after.filter((c: { order_id: number }) => c.order_id === oid),
  ).toHaveLength(1);
  const full = await (await agent(request, `/runs/${run.id}`, bearer)).json();
  const cursor = full.events[1].id;
  const events = await (
    await agent(request, `/runs/${run.id}/events?after=${cursor}`, bearer)
  ).text();
  const ids = [...events.matchAll(/^id: (\d+)/gm)].map((m) => Number(m[1]));
  expect(ids.length).toBeGreaterThan(0);
  expect(ids.every((id) => id > cursor)).toBe(true);
  expect(new Set(ids).size).toBe(ids.length);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(async () =>
      page
        .locator(".sidebar")
        .evaluate((el) => el.getBoundingClientRect().right),
    )
    .toBeLessThanOrEqual(1);
  await page.screenshot({
    path: resolve("../../.local/screenshots/p2-mobile.png"),
    fullPage: true,
    animations: "disabled",
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    ),
  ).toBe(true);
  expect(errors).toEqual([]);
});

test("P2 ownership, request idempotency, stopping and no automatic provider fallback", async ({
  page,
  request,
}) => {
  const bearer = await customer(request),
    stranger = await customer(request);
  const session = await (await agent(request, "/sessions", bearer, {})).json();
  const body = {
    message: "测试慢响应",
    provider: "fixture",
    request_id: randomUUID(),
  };
  const first = await (
    await agent(request, `/sessions/${session.id}/runs`, bearer, body)
  ).json();
  const replay = await (
    await agent(request, `/sessions/${session.id}/runs`, bearer, body)
  ).json();
  expect(replay.id).toBe(first.id);
  for (const path of [
    `/sessions/${session.id}`,
    `/runs/${first.id}`,
    `/runs/${first.id}/events`,
  ])
    expect((await agent(request, path, stranger)).status()).toBe(404);
  expect(
    (await agent(request, `/runs/${first.id}/stop`, stranger, {})).status(),
  ).toBe(404);
  expect((await agent(request, "/sessions", "")).status()).toBe(401);
  await login(page, bearer);
  await page.getByRole("button", { name: "测试慢响应", exact: true }).click();
  await page.getByRole("button", { name: "停止生成", exact: true }).click();
  await expect(page.locator(".agent-state").last()).toContainText("已停止");
  const stopped = await (
    await agent(request, `/runs/${first.id}`, bearer)
  ).json();
  expect(stopped.status).toBe("STOPPED");
  expect(
    stopped.events.some((e: { kind: string }) => e.kind === "operation"),
  ).toBe(false);
  expect(
    (
      await agent(request, `/sessions/${session.id}/runs`, bearer, {
        ...body,
        provider: "unknown",
        request_id: randomUUID(),
      })
    ).status(),
  ).toBe(503);
});

test("M3 seeded demo: compare, verify all three clauses and retain confirmation across reload", async ({
  page, request,
}) => {
  test.skip(process.env.SHOP_AGENT_STACK_M3_SEEDED !== "true", "Requires disposable seeded fixture demo");
  const target = new URL(process.env.SHOP_AGENT_STACK_WEB_URL || "http://127.0.0.1:18030");
  expect(target.hostname).toBe("127.0.0.1");
  const bearer = await customer(request);
  const oid = await paidOrder(request, bearer);
  await login(page, bearer);
  await send(page, "请对比两款杯子的价格与规格");
  await expect(page.getByText("标价最低的是", { exact: false }).first()).toBeVisible();
  await page.locator(".agent-process summary").last().click();
  const panel = page.getByLabel("本次执行详情").last();
  await expect(panel).toContainText("商品对比");
  await expect(panel).toContainText("模型调用 0 次");
  await expect(panel).toContainText("测试引擎 2 次");
  await page.locator(".agent-process summary").last().click();
  await send(page, "两笔订单各挑一件合起来退，金额按标价算可以吗？");
  for (const claim of ["不同订单需分别办理", "仅支持整单售后", "不按商品标价计算"]) {
    await expect(page.getByText(claim, { exact: false }).first()).toBeVisible();
  }
  await expect(page.getByText("查看原文", { exact: false })).toHaveCount(3);
  const confirm = page.getByRole("button", { name: "确认提交售后" });
  await expect(confirm).toHaveCount(0);
  await send(page, "查询我的订单");
  await expect(page.locator(".agent-data-card").filter({ hasText: `订单 #${oid}` })).toBeVisible();
  await send(page, `申请售后，订单 ${oid}，原因：尺寸不合适`);
  await expect(confirm).toBeVisible();
  await page.reload();
  await expect(confirm).toBeVisible();
  await expect(page.locator(".agent-success")).toHaveCount(0);
  await confirm.click();
  await expect(page.locator(".agent-success")).toContainText("售后申请已提交");
});

test.describe("M4.1 seeded shopping memory", () => {
  test.beforeEach(() => {
    const url = process.env.SHOP_AGENT_STACK_WEB_URL;
    test.skip(process.env.SHOP_AGENT_STACK_M41_SEEDED !== "true" || !url,
      "Requires a disposable, seeded, local fixture demo");
    expect(new URL(url!).hostname).toBe("127.0.0.1");
  });

  test("explicit consent, account isolation, new sessions, override and forget", async ({ page, request }) => {
    const bearer = await customer(request);
    const other = await customer(request);
    const prefs = async (owner = bearer) => {
      const response = await agent(request, "/shopping-memory", owner);
      expect(response.status()).toBe(200);
      return response.json();
    };
    const button = (name: string) => page.getByRole("button", { name, exact: true });
    const dialog = page.getByRole("dialog", { name: "购物偏好" });
    const input = page.getByLabel("发送给购物助手");
    let runs = 0;
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().endsWith("/runs")) runs++;
    });
    const capture = async (name: string) => {
      if (process.env.SHOP_AGENT_STACK_M41_SCREENSHOTS !== "true") return;
      const dir = resolve("../../.local/m41-screenshots");
      mkdirSync(dir, { recursive: true });
      await page.screenshot({ path: resolve(dir, name + ".png"), animations: "disabled" });
    };
    await login(page, bearer);
    const empty = { enabled: false, revision: 0, items: [] };
    const prompt = "我买水杯通常喜欢不锈钢，尽量不选塑料。请帮我记住。";
    await send(page, prompt);
    await expect(dialog.getByLabel("偏爱材质")).toHaveValue("不锈钢");
    await expect(dialog.getByLabel("避开材质")).toHaveValue("塑料");
    await capture("m41-preview");
    expect(await prefs()).toMatchObject(empty);
    await button("仅本次").click();
    await expect(input).toHaveValue(/本次忽略长期偏好.*不锈钢.*塑料/);
    await button("新对话").click();
    await expect(input).toHaveValue("");
    expect(await prefs()).toMatchObject(empty);
    await send(page, "请记住我喜欢玻璃，尽量不选塑料。");
    await expect(dialog.getByLabel("偏爱材质")).toHaveValue("玻璃");
    await button("开启并记住").click();
    await expect(dialog).toContainText("购物偏好已保存");
    await button("关闭").click();
    expect(runs).toBe(0);
    const saved = await prefs();
    expect(saved).toMatchObject({ enabled: true, revision: 1,
      items: [{ key: "avoid_material", value: "塑料" }, { key: "material", value: "玻璃" }] });
    expect(await prefs(other)).toMatchObject(empty);
    await page.reload();
    await expect(page.getByLabel("选择模型服务")).toHaveValue("fixture");
    const check = async (text: string, event: string, material?: string) => {
      await button("新对话").click();
      await expect(page.locator(".agent-turn")).toHaveCount(0);
      await send(page, text);
      await expect(page.locator(".agent-state")).toHaveAttribute("data-status", "COMPLETED", { timeout: 20000 });
      if (material) await expect(page.locator(".agent-answer")).toContainText("标注材质：" + material);
      await page.locator(".agent-process summary").click();
      await expect(page.locator(".memory-event")).toContainText(event);
    };
    await check("推荐一款水杯", "已应用", "玻璃");
    await capture("m41-recall");
    await check("这次我想要陶瓷，推荐一款水杯", "本次要求已覆盖", "陶瓷");
    await capture("m41-override");
    expect(await prefs()).toEqual(saved);
    await check("推荐一款水杯", "已应用", "玻璃");
    await button("购物偏好").click();
    await button("停用").click();
    await button("确认停用").click();
    await expect(dialog).toContainText("购物偏好已停用");
    await button("关闭").click();
    await check("推荐一款水杯", "未开启");
    await button("购物偏好").click();
    await button("开启").click();
    await button("确认开启").click();
    await expect(dialog).toContainText("购物偏好已开启");
    await button("删除偏爱材质").click();
    await button("确认删除").click();
    await expect(dialog).toContainText("已删除偏爱材质");
    expect((await prefs()).items).toMatchObject([{ key: "avoid_material" }]);
    await button("清空偏好").click();
    await button("确认清空").click();
    await expect(dialog).toContainText("购物偏好已清空");
    await button("关闭").click();
    await check("推荐一款水杯", "本轮无需使用");
    expect((await prefs()).items).toEqual([]);
    expect(await prefs(other)).toMatchObject(empty);
  });

  test("M5.2 scene consent, fresh session, override, deletion and context receipt", async ({ page, request }) => {
    const owner = await customer(request);
    const other = await customer(request);
    const prefs = async (token: string) => (await agent(request, "/shopping-memory",token)).json();
    const button = (name: string) => page.getByRole("button",{name,exact:true});
    await login(page,owner);
    await button("购物偏好").click();
    await button("添加水杯场景").click();
    await page.getByLabel("使用场景").selectOption("desk");
    await page.getByLabel("场景材质").selectOption("玻璃");
    expect((await prefs(owner)).scenes).toBeUndefined();
    await button("确认保存场景").click();
    await expect(page.getByRole("dialog")).toContainText("场景偏好已保存");
    await button("关闭").click();
    expect((await prefs(other)).scenes).toBeUndefined();
    const saved=await prefs(owner);
    expect(saved.scenes).toHaveLength(1);
    await page.reload();
    async function check(text:string, expected:string | null) {
      await button("新对话").click();
      await expect(page.locator(".agent-turn")).toHaveCount(0);
      await send(page,text);
      await expect(page.locator(".agent-state")).toHaveAttribute("data-status","COMPLETED",{timeout:20000});
      await page.locator(".agent-process summary").click();
      await expect(page.locator(".context-receipt")).toContainText("初始上下文");
      if(expected) await expect(page.locator(".agent-answer")).toContainText("标注材质："+expected);
      if(expected==="玻璃") await expect(page.locator(".context-receipt")).toContainText("场景");
      else await expect(page.locator(".context-receipt")).not.toContainText("场景");
    }
    await check("推荐一款工位用的水杯","玻璃");
    await check("这次给朋友买，推荐一款办公室用的陶瓷水杯","陶瓷");
    expect(await prefs(owner)).toEqual(saved);
    await page.setViewportSize({width:390,height:844});
    await button("购物偏好").click();
    await button("删除办公水杯场景").click();
    await button("确认删除").click();
    await expect(page.getByRole("dialog")).toContainText("场景偏好已删除");
    await button("关闭").click();
    expect((await prefs(owner)).scenes).toBeUndefined();
    await check("推荐一款工位用的水杯",null);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  });

  test("stale editor reloads without overwriting the newer change", async ({ page, request }) => {
    const bearer = await customer(request);
    await login(page, bearer);
    const button = (name: string) => page.getByRole("button", { name, exact: true });
    const dialog = page.getByRole("dialog", { name: "购物偏好" });
    await send(page, "请记住我喜欢玻璃");
    await button("开启并记住").click();
    await button("编辑偏爱材质").click();
    await dialog.getByLabel("偏爱材质").selectOption("陶瓷");
    const sibling = await agent(request, "/shopping-memory", bearer, {
      action: "save", enabled: true, confirmed: true, revision: 1, values: { material: "不锈钢" },
    });
    expect(sibling.status()).toBe(200);
    await button("确认保存").click();
    await expect(dialog.getByRole("alert")).toContainText("此次修改未重发");
    await expect(dialog.locator(".memory-items")).toContainText("不锈钢");
    const read = await agent(request, "/shopping-memory", bearer);
    expect(await read.json()).toMatchObject({ revision: 2, items: [{ key: "material", value: "不锈钢" }] });
    await button("编辑偏爱材质").click();
    await dialog.getByLabel("偏爱材质").selectOption("陶瓷");
    await button("确认保存").click();
    await expect(dialog.locator(".memory-items")).toContainText("陶瓷");
    expect(await (await agent(request, "/shopping-memory", bearer)).json())
      .toMatchObject({ revision: 3, items: [{ key: "material", value: "陶瓷" }] });
  });
});

test.describe("M4.2 seeded supervisor", () => {
  test.beforeEach(() => {
    const url = process.env.SHOP_AGENT_STACK_WEB_URL;
    test.skip(process.env.SHOP_AGENT_STACK_M42_SEEDED !== "true" || !url,
      "Requires a disposable, seeded, local fixture demo");
    expect(new URL(url!).hostname).toBe("127.0.0.1");
  });

  async function paidCup(request: APIRequestContext, token: string) {
    let addresses = await business(request, "/member/address/list", token);
    if (!addresses.length) {
      await business(request, "/member/address/add", token, {
        name: "Synthetic", phoneNumber: "00000000000", defaultStatus: 0,
        province: "Test", city: "Test", region: "Test", detailAddress: "Fixture",
      });
      addresses = await business(request, "/member/address/list", token);
    }
    const product = await business(request, "/product/detail/10007", token);
    const sku = product.skuStockList[0];
    expect(Number(sku.price)).toBe(49);
    await business(request, "/cart/add", token, {
      productId: 10007, productSkuId: sku.id, productSkuCode: sku.skuCode,
      productCategoryId: product.productCategoryId, quantity: 1, price: sku.price,
      productName: product.name, productPic: product.pic, productBrand: product.brandName,
      productSn: product.productSn,
    });
    const cart = await business(request, "/cart/list", token);
    expect(cart).toHaveLength(1);
    const { order } = await business(request, "/order/generateOrder", token, {
      memberReceiveAddressId: addresses[0].id, payType: 0, cartIds: [cart[0].id],
    });
    expect(Number(order.payAmount)).toBe(49);
    await business(request, `/shop_agent_stack/orders/${order.id}/simulate-payment`, token, {});
    return order.id as number;
  }

  async function enable(page: Page) {
    await expect(page.getByLabel("选择模型服务")).toHaveValue("fixture");
    const toggle = page.getByRole("switch", { name: "多角色协作" });
    await expect(toggle).toBeEnabled();
    if (await toggle.getAttribute("aria-checked") !== "true") await toggle.click();
    await expect(toggle).toHaveAttribute("aria-checked", "true");
  }

  async function example(page: Page) {
    await enable(page);
    await page.getByRole("button", { name: "填入示例" }).click();
    await expect(page.getByLabel("发送给购物助手")).toHaveValue(/上次买的杯子.*120%/);
    await page.getByRole("button", { name: "发送消息", exact: true }).click();
  }

  async function completed(page: Page, count: number, lookup = true) {
    const turns = page.locator(".agent-turn");
    await expect(turns).toHaveCount(count);
    const turn = turns.last();
    await expect(turn.locator(".agent-state")).toHaveAttribute("data-status", "COMPLETED", { timeout: 20000 });
    if (lookup) await expect(turn.locator(".supervisor-trace [data-role=order]")).toBeVisible();

    await expect(page.getByRole("button", { name: "确认提交售后" })).toHaveCount(0);
    return turn;
  }

  async function capture(page: Page, name: string) {
    if (process.env.SHOP_AGENT_STACK_M42_SCREENSHOTS !== "true") return;
    const dir = resolve("../../.local/m42-screenshots");
    mkdirSync(dir, { recursive: true });
    await page.screenshot({ path: resolve(dir, name + ".png"), animations: "disabled" });
  }

  test("M5.1 choose two scheduling strategies and recover the original receipts", async ({ page, request }) => {
    const bearer = await customer(request);
    await paidCup(request, bearer);
    await login(page, bearer);
    for (const [mode, label, count] of [["react", "ReAct 逐步决策", 3], ["plan_execute", "先规划后执行", 1]] as const) {
      await enable(page);
      await page.getByLabel("执行策略").selectOption(mode);
      await example(page);
      const turn = await completed(page, 1);
      await expect(turn.locator(".agent-text")).toContainText("58.80 元");
      await expect(turn.locator(".agent-text")).toContainText(/\[P\d+V\d+C\d+\]/);
      await expect(turn.locator(".supervisor-heading")).toContainText(label);
      const rid = await turn.getAttribute("data-run-id");
      const run = await (await agent(request, `/runs/${rid}`, bearer)).json();
      const events: RunEvent[] = run.events;
      expect(events.filter(e => e.kind === "harness" && e.data.phase === "plan")).toHaveLength(count);
      expect(events.filter(e => e.kind === "assistant")).toHaveLength(1);
      expect(events.filter(e => e.kind === "tool" && e.data.status === "completed")).toHaveLength(7);
      expect(events.filter(e => ["preview","operation","usage"].includes(e.kind))).toHaveLength(0);
      await page.reload();
      const loaded = await completed(page, 1);
      await expect(loaded.locator(".supervisor-heading")).toContainText(label);
      await loaded.locator(".agent-process summary").click();
      await expect(loaded.locator(".supervisor-decision")).toHaveCount(count);
      await page.setViewportSize({ width:390, height:844 });
      await enable(page);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      await page.getByRole("button", { name:"新对话", exact:true }).click();
      await expect(page.locator(".agent-turn")).toHaveCount(0);
    }
    expect(await business(request, "/shop_agent_stack/after-sales", bearer)).toEqual([]);
  });

  test("paid cup, policy, replacement, follow-up and account preference isolation", async ({ page, request }) => {
    const bearer = await customer(request);
    const oid = await paidCup(request, bearer);
    const prefs = async (data?: unknown) => {
      const response = await agent(request, "/shopping-memory", bearer, data);
      expect(response.status()).toBe(200);
      return response.json();
    };
    const saved = await prefs({
      action: "save", revision: 0, confirmed: true, enabled: true,
      values: { material: "不锈钢", avoid_material: "塑料" },
    });
    expect(saved).toMatchObject({ enabled: true, revision: 1,
      items: [{ key: "avoid_material", value: "塑料" }, { key: "material", value: "不锈钢" }] });

    const check = async (count: number, memory: string, policy: boolean) => {
      const turn = await completed(page, count);
      const answer = turn.locator(".agent-text");
      await expect(answer).toContainText(`#${oid}`);
      await expect(answer).toContainText("标价不超过 58.80 元");
      await expect(answer).toContainText("容量大于 90 mL");
      await expect(answer).toContainText("澄光 直身玻璃杯");
      await expect(turn.locator(".supervisor-trace [data-role=product]")).toBeVisible();
      if (policy) {
        await expect(turn.locator(".supervisor-trace [data-role=policy]")).toBeVisible();
        await expect(answer).toContainText("申请条件");
        await expect(answer).toContainText(/\[P\d+V\d+C\d+\]/);
      }
      const rid = await turn.getAttribute("data-run-id");
      const run = await (await agent(request, `/runs/${rid}`, bearer)).json();
      expect(run.events).toContainEqual(expect.objectContaining({ kind: "tool",
        data: expect.objectContaining({ name: "get_my_order", status: "completed" }) }));
      expect(run.events.some((e: { kind: string }) => ["preview", "operation"].includes(e.kind))).toBe(false);
      const details = turn.locator(".agent-process");
      if (!(await details.evaluate(node => node.hasAttribute("open")))) await details.locator("summary").click();
      await expect(turn.locator(".supervisor-timeline")).toContainText("订单核实");
      await expect(turn.locator(".supervisor-timeline")).toContainText("商品筛选");
      await expect(turn.locator(".memory-event")).toContainText(memory);
      await details.locator("summary").click();
      await turn.locator(".supervisor-trace").scrollIntoViewIfNeeded();
    };
    await login(page, bearer);
    await example(page);
    await check(1, "已应用", true);
    await capture(page, "m42-recommend");
    await page.reload();
    await enable(page);
    await check(1, "已应用", true);
    await send(page, "这次给朋友买，塑料也可以。先别提交售后。");
    await check(2, "本次要求已覆盖", false);
    await capture(page, "m42-follow-up");
    expect(await prefs()).toEqual(saved);

    const fresh = async (memory: string) => {
      await page.getByRole("button", { name: "新对话", exact: true }).click();
      await expect(page.locator(".agent-turn")).toHaveCount(0);
      await example(page);
      await check(1, memory, true);
    };
    await fresh("已应用");
    expect(await prefs()).toEqual(saved);
    const cleared = await prefs({ action: "clear", confirmed: true, revision: saved.revision });
    expect(cleared.items).toEqual([]);
    await fresh("本轮无需使用");
    expect((await prefs()).items).toEqual([]);
    expect(await business(request, "/shop_agent_stack/after-sales", bearer)).toEqual([]);
  });

  test("M4.3 seeded A2A policy planning makes one decision and preserves it on reload", async ({ page, request }) => {
    test.skip(process.env.SHOP_AGENT_STACK_M43_SEEDED !== "true", "Requires the optional A2A demo");
    const offline = process.env.SHOP_AGENT_STACK_M43_OFFLINE === "true";
    const decision = offline ? "fallback" : "accepted";
    const bearer = await customer(request);
    const oid = await paidCup(request, bearer);
    await login(page, bearer);
    await example(page);

    async function inspect() {
      const turn = await completed(page, 1);
      const rid = await turn.getAttribute("data-run-id");
      expect(rid).toBeTruthy();
      const details = turn.locator(".agent-process");
      if (!(await details.evaluate(node => node.hasAttribute("open")))) await details.locator("summary").click();
      const receipt = details.locator(".supervisor-delegation");
      await expect(receipt).toHaveCount(1);
      await expect(receipt).toHaveAttribute("data-state", decision);
      await expect(receipt).toContainText("A2A 政策检索规划");
      await expect(receipt).toContainText(offline ? "已切换到本地方案" : "已采用远端方案");
      await expect(receipt).toContainText("商城负责检索与条款核验");
      const answer = turn.locator(".agent-text");
      await expect(answer).toContainText(`本人订单 #${oid}。`);
      await expect(answer).toContainText("标价不超过 58.80 元");
      await expect(answer).toContainText("澄光 直身玻璃杯");
      const citation = turn.locator(".agent-citations a");
      await expect(citation).toHaveCount(1);
      await expect(citation).toContainText("商城售后申请资格说明");
      await expect(citation).toHaveAttribute("href", /^\/app\/policies\?policy=\d+&version=\d+#clause-1$/);
      await expect(turn.locator(".agent-preview")).toHaveCount(0);

      const response = await agent(request, `/runs/${rid}`, bearer);
      expect(response.status()).toBe(200);
      const { events }: { events: RunEvent[] } = await response.json();
      const of = (kind: string) => events.filter(event => event.kind === kind).map(event => event.data);
      const receipts = of("delegation");
      expect(receipts.every(r => r.protocol === "a2a/1.0")).toBe(true);
      expect(receipts.filter(r => r.state === "requested")).toHaveLength(1);
      expect(receipts.filter(r => !["requested", "working"].includes(String(r.state)))
        .map(r => r.state)).toEqual([decision]);
      for (const r of receipts) {
        expect(Object.keys(r).every(k => ["protocol", "state", "elapsed_ms", "reason"].includes(k))).toBe(true);
      }
      expect(of("state").map(e => e.status)).toEqual(["QUEUED", "RUNNING", "COMPLETED"]);
      expect(of("assistant")).toHaveLength(1);
      expect(of("product_sources")).toHaveLength(1);
      expect(of("preview").length + of("operation").length).toBe(0);
      expect(of("tool").filter(e => e.name === "search_policies").map(e => e.status))
        .toEqual(["started", "completed"]);
      // The host reads the policy once for verification and again before publishing.
      expect(of("tool").filter(e => e.name === "get_policy_source" && e.status === "completed")).toHaveLength(2);
      expect(of("citations")).toHaveLength(1);
      const sources = of("citations")[0].sources as { citation_id: string }[];
      expect(sources).toHaveLength(1);
      expect(sources[0].citation_id).toMatch(/^P\d+V\d+C1$/);
      await expect(answer).toContainText(`[${sources[0].citation_id}]`);
      await receipt.evaluate(node => node.scrollIntoView({ block: "start" }));
      return { rid, eventIds: events.map(e => e.id), label: await receipt.innerText(),
        answer: await answer.innerText(), source: await citation.getAttribute("href") };
    }

    const original = await inspect();
    const dir = resolve("../../.local/m43-screenshots");
    mkdirSync(dir, { recursive: true });
    await page.screenshot({ path: resolve(dir, `m43-${decision}.png`), animations: "disabled" });
    await page.reload();
    expect(await inspect()).toEqual(original);
    expect(await business(request, "/shop_agent_stack/after-sales", bearer)).toEqual([]);
  });

  test("two paid orders require clarification before choosing a replacement", async ({ page, request }) => {
    const bearer = await customer(request);
    const first = await paidCup(request, bearer);
    const second = await paidCup(request, bearer);
    expect(first).not.toBe(second);
    await login(page, bearer);
    await enable(page);
    await send(page, "上次买的杯子漏水了，找个容量更大的，最多贵两成。");
    const turn = await completed(page, 1);
    await expect(turn.locator(".agent-text")).toContainText("请提供要核对的本人订单编号");
    await expect(turn.locator(".agent-text")).not.toContainText("标价不超过");
    await expect(turn.locator(".agent-text")).not.toContainText("候选");
    await turn.locator(".agent-process summary").click();
    await expect(turn.locator(".supervisor-timeline")).toBeVisible();
    await expect(turn.locator(".agent-tool")).toHaveCount(1);
    await capture(page, "m42-clarify");
    await send(page, `订单 ${first}`);
    const selected = await completed(page, 2);
    await expect(selected.locator(".agent-text")).toContainText(`本人订单 #${first}。`);
    await expect(selected.locator(".agent-text")).toContainText("58.80 元");

    await send(page, "上次买的杯子想换更大的，最多贵两成，也不超过 30 元");
    await expect((await completed(page, 3)).locator(".agent-text")).toContainText("本人订单编号");
    await send(page, "这次给朋友买，塑料也可以。先别提交售后。");
    const pending = await completed(page, 4, false);
    await expect(pending.locator(".agent-text")).toContainText("本人订单编号");
    await expect(pending.locator(".agent-text")).not.toContainText("候选");
    const pendingId = await pending.getAttribute("data-run-id");
    const run = await (await agent(request, `/runs/${pendingId}`, bearer)).json();
    expect(run.events.some((event: {kind: string}) =>
      ["tool", "product_sources", "preview", "operation"].includes(event.kind))).toBe(false);
    await send(page, `订单 ${second}`);
    const resolved = await completed(page, 5);
    await expect(resolved.locator(".agent-text")).toContainText(`本人订单 #${second}。`);
    await expect(resolved.locator(".agent-text")).toContainText("标价不超过 30.00 元");
    expect(await business(request, "/shop_agent_stack/after-sales", bearer)).toEqual([]);
  });
});

test("M4.5 disconnect a live SSE response and resume without losing or duplicating events", async ({
  request, baseURL,
}) => {
  expect(new URL(baseURL!).hostname).toBe("127.0.0.1");
  const bearer = await customer(request);
  const session = await (await agent(request, "/sessions", bearer, {})).json();
  const run = await (await agent(request, `/sessions/${session.id}/runs`, bearer, {
    message: "测试慢响应", provider: "fixture", request_id: randomUUID(),
  })).json();
  const url = new URL(`/api/agent/runs/${run.id}/events`, baseURL);
  const options = { headers: { Authorization: bearer }, redirect: "error" as const };
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(15000) });
  expect(response.status).toBe(200);
  expect(response.headers.get("content-type")).toContain("text/event-stream");
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let received = "";
  try {
    while (!received.includes("\n\n")) {
      const packet = await reader.read();
      expect(packet.done).toBe(false);
      received += packet.value;
    }
  } finally {
    await reader.cancel();
  }
  const cursor = Number(received.match(/^id: (\d+)/m)?.[1]);
  expect(cursor).toBeGreaterThan(0);
  const path = `/runs/${run.id}`;
  const current = await (await agent(request, path, bearer)).json();
  expect(["RUNNING", "QUEUED"]).toContain(current.status);
  url.searchParams.set("after", String(cursor));
  const replay = await fetch(url, { ...options, signal: AbortSignal.timeout(20000) });
  expect(replay.status).toBe(200);
  const ids = [cursor, ...Array.from((await replay.text()).matchAll(/^id: (\d+)/gm), m => Number(m[1]))];
  const saved = await (await agent(request, path, bearer)).json();
  expect(saved.status).toBe("COMPLETED");
  expect(ids.length).toBeGreaterThan(1);
  expect(ids).toEqual(saved.events.map((e: RunEvent) => e.id));
  expect(new Set(ids).size).toBe(ids.length);
  expect(saved.events.filter((e: RunEvent) => e.kind === "assistant")).toHaveLength(1);
});
