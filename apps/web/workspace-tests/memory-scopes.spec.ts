import { expect, test, type Page } from "@playwright/test";

const target = { recipient: "father", category: "背包", scene: "commute" };
const settings = { nickname: "演示访客", compact: false, default_provider: "fixture", providers: [
  { id: "fixture", label: "合成演示", model: "无模型调用", configured: true, test: true },
] };
const options = { material: ["玻璃", "塑料"], avoid_material: ["玻璃", "塑料"],
  style: ["简约", "运动"], category: ["水杯", "耳机", "背包", "键盘", "台灯"] };
const record = { ...target, values: { style: "简约" }, confirmed: true, version: 1,
  source: "manual", expires_at: 2100000000 };

async function openMemory(page: Page, initial?: object[], conflict = false) {
  const writes: object[] = [];
  let revision = 1, enabled = !!initial, scopes = initial;
  await page.addInitScript(() => sessionStorage.setItem("shop_agent_stack_portal", "synthetic-workspace-test"));
  await page.route("**/*", async route => {
    const req = route.request();
    const { hostname, pathname } = new URL(req.url());
    if (hostname !== "127.0.0.1") return route.abort();
    if (!pathname.startsWith("/api/")) return route.continue();
    if (pathname === "/api/portal/sso/info") return route.fulfill({ json: { code: 200, data: { id: 1, username: "演示访客" } } });
    if (pathname === "/api/agent/settings") return route.fulfill({ json: settings });
    if (pathname === "/api/agent/sessions") return route.fulfill({ json: [] });
    if (pathname === "/api/agent/shopping-memory/preview")
      return route.fulfill({ json: { options, revision, enabled, scopes, items: [], proposed: { material: "玻璃" } } });
    if (pathname !== "/api/agent/shopping-memory") return route.abort();
    if (req.method() === "POST") {
      const mutation = req.postDataJSON();
      writes.push(mutation);
      revision++;
      if (conflict) {
        scopes = [{ ...record, version: revision, values: { style: "运动" } }];
        return route.fulfill({ status: 409, json: {} });
      }
      if (mutation.enabled !== undefined) enabled = mutation.enabled;
      if (mutation.action === "save_scope") scopes = [{ ...record, version: revision, values: mutation.values }];
      if (["delete_scope", "clear"].includes(mutation.action)) scopes = [];
    }
    return route.fulfill({ json: { options, revision, enabled, scopes, items: [], scenes: [] } });
  });
  await page.goto("/app/assistant");
  const button = (name: string) => page.getByRole("button", { name, exact: true });
  await button("购物偏好").click();
  const dialog = page.getByRole("dialog", { name: "购物偏好" });
  const field = (name: string) => dialog.getByRole("combobox", { name, exact: true });
  const fits = async () => {
    for (const el of [page.locator("html"), dialog, dialog.locator(".memory-body"), dialog.locator(".memory-actions")])
      expect(await el.evaluate(n => n.scrollWidth <= n.clientWidth)).toBeTruthy();
  };
  return { writes, button, dialog, field, fits };
}

for (const width of [1280, 320]) {
  test("专属偏好须确认，编辑替换整组，删除仅指定组 " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    const { writes, button, dialog, field, fits } = await openMemory(page);
    await expect(dialog).toContainText("本机只读选品");
    await expect(dialog).toContainText("给爸爸推荐一款通勤背包");
    await fits();
    await button("添加专属偏好").click();
    const save = button("开启并保存专属偏好");
    await expect(save).toBeDisabled();
    await field("为谁选购").selectOption("father");
    await field("商品品类").selectOption("背包");
    await field("适用场景").selectOption("commute");
    await field("偏爱材质").selectOption("塑料");
    await field("避开材质").selectOption("塑料");
    await expect(dialog.getByRole("alert")).toContainText("不能相同");
    await expect(save).toBeDisabled();
    await field("偏爱材质").selectOption("");
    await field("偏好风格").selectOption("简约");
    await dialog.getByRole("radio", { name: "30 天" }).check();
    await fits();
    expect(writes).toHaveLength(0);
    await save.click();
    await expect(dialog.getByRole("status")).toContainText("专属偏好已保存");
    expect(writes).toEqual([{ ...target, action: "save_scope", enabled: true, revision: 1,
      confirmed: true, ttl_days: 30, values: { style: "简约", avoid_material: "塑料" } }]);
    const row = dialog.getByRole("listitem").filter({ hasText: "爸爸 · 背包 · 通勤" });
    await expect(row).toContainText("手动设置");
    await expect(row).toContainText("版本 2");
    await expect(row.locator("time")).toHaveAttribute("datetime", new Date(record.expires_at * 1000).toISOString());
    await fits();
    await button("编辑爸爸 · 背包 · 通勤").click();
    await expect(field("偏好风格")).toHaveValue("简约");
    await field("避开材质").selectOption("");
    await field("偏好风格").selectOption("运动");
    await button("确认保存专属偏好").click();
    await expect(row).toContainText("版本 3");
    await expect(row).not.toContainText("塑料");
    expect(writes[1]).toEqual({ ...target, action: "save_scope", enabled: true, revision: 2,
      confirmed: true, ttl_days: 90, values: { style: "运动" } });
    await button("删除爸爸 · 背包 · 通勤").click();
    await button("取消").click();
    expect(writes).toHaveLength(2);
    await button("删除爸爸 · 背包 · 通勤").click();
    await button("确认删除").click();
    await expect(dialog.getByRole("status")).toContainText("专属偏好已删除");
    expect(writes[2]).toEqual({ ...target, action: "delete_scope", revision: 3, confirmed: true });
    await expect(button("清空偏好")).toHaveCount(0);
  });
}

test("重复范围不能覆盖，过期版本刷新后不重发", async ({ page }) => {
  const { writes, dialog, button, field } = await openMemory(page, [record], true);
  await button("添加专属偏好").click();
  await field("为谁选购").selectOption("father");
  await field("商品品类").selectOption("背包");
  await field("适用场景").selectOption("commute");
  await expect(dialog.getByRole("alert")).toContainText("已保存");
  await expect(button("确认保存专属偏好")).toBeDisabled();
  await button("取消").click();
  await button("删除爸爸 · 背包 · 通勤").click();
  await button("确认删除").click();
  await expect(dialog.getByRole("alert")).toContainText("此次修改未重发");
  await expect(dialog.getByRole("listitem")).toContainText("运动");
  expect(writes).toHaveLength(1);
});

test("停用保留专属偏好，清空统计所有范围", async ({ page }) => {
  const { dialog, button, writes } = await openMemory(page, [record, { ...record, recipient: "self", scene: "any" }]);
  await button("停用").click();
  await button("确认停用").click();
  await expect(dialog.getByRole("status")).toContainText("已停用");
  await expect(dialog.getByRole("listitem")).toHaveCount(2);
  for (const entry of ["添加专属偏好", "编辑爸爸 · 背包 · 通勤", "添加偏好", "添加水杯场景"]) {
    await button(entry).click();
    await expect(dialog).toContainText("保存将重新开启本账户的购物偏好，其他未到期的记录也会恢复使用");
    await button("取消").click();
  }
  expect(writes).toHaveLength(1);
  await button("清空偏好").click();
  await expect(dialog).toContainText("全部 2 项");
  await button("确认清空").click();
  await expect(dialog.getByRole("status")).toContainText("已清空");
  expect(writes).toEqual([{ action: "set_enabled", revision: 1, enabled: false, confirmed: true },
    { action: "clear", revision: 2, confirmed: true }]);
});

test("切换收礼人清空未保存的草稿，确认保存会重新开启账户偏好", async ({ page }) => {
  const { dialog, button, field, writes } = await openMemory(page, [record]);
  await button("停用").click();
  await button("确认停用").click();
  await expect(dialog.getByRole("status")).toContainText("已停用");
  await button("添加专属偏好").click();
  await field("商品品类").selectOption("背包");
  await field("偏好风格").selectOption("运动");
  await field("为谁选购").selectOption("mother");
  await expect(field("偏好风格")).toHaveValue("");
  await expect(button("开启并保存专属偏好")).toBeDisabled();
  await button("取消").click();
  await button("编辑爸爸 · 背包 · 通勤").click();
  await dialog.getByRole("radio", { name: "180 天" }).check();
  await button("开启并保存专属偏好").click();
  await expect(dialog.getByRole("status")).toContainText("已保存");
  await expect(button("停用")).toBeVisible();
  expect(writes[1]).toEqual({ ...target, action: "save_scope", values: { style: "简约" },
    enabled: true, confirmed: true, ttl_days: 180, revision: 2 });
});

test("已有专属记录时，偏好预览的仅本次仍只生成草稿", async ({ page }) => {
  const { dialog, field, button, writes } = await openMemory(page, [record]);
  await expect(dialog).toContainText("爸爸 · 背包 · 通勤");
  await button("关闭").click();
  const input = page.getByLabel("发送给购物助手");
  await input.fill("请记住我喜欢玻璃。");
  await button("发送消息").click();
  await expect(field("偏爱材质")).toHaveValue("玻璃");
  await button("仅本次").click();
  await expect(input).toHaveValue(/本次忽略长期偏好.*玻璃/);
  expect(writes).toHaveLength(0);
});

for (const [issue, invalid] of Object.entries({
  "越界字段": { values: { category: "背包" } }, "未确认": { confirmed: false },
  "版本超前": { version: 2 }, "非法来源": { source: "inferred" },
})) test("拒绝读取异常记录 · " + issue, async ({ page }) => {
  const { dialog, button, writes } = await openMemory(page, [{ ...record, ...invalid }]);
  await expect(dialog.getByRole("alert")).toContainText("暂时无法读取");
  await expect(button("清空偏好")).toHaveCount(0);
  expect(writes).toHaveLength(0);
});
