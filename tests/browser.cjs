// Run after uv sync, npm install and npm run build. Uses isolated projects with a shared temporary DT_HOME.
const assert = require("node:assert/strict");
const { execFileSync, spawn } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

const root = path.resolve(__dirname, "..");
const folder = fs.realpathSync(
  fs.mkdtempSync(path.join(os.tmpdir(), "dt-browser-")),
);
const project = path.join(folder, "field-notes");
const other = path.join(folder, "side-project");
const emptyProject = path.join(
  folder,
  "empty-project-with-a-deliberately-long-name",
);
const images = process.env.DT_BROWSER_IMAGES || path.join(root, "outputs");
const env = {
  // Never inherit tokens, Git settings or user data paths into demo commands.
  HOME: folder,
  PATH: process.env.PATH,
  TMPDIR: folder,
  PYTHONNOUSERSITE: "1",
  PYTHONDONTWRITEBYTECODE: "1",
  DT_HOME: path.join(folder, "state"),
  CODEX_HOME: path.join(folder, "empty-codex"),
  GIT_CONFIG_GLOBAL: os.devNull,
  GIT_CONFIG_NOSYSTEM: "1",
  TZ: "UTC",
};
const dt = path.join(root, ".venv/bin/dt");
const options = { cwd: root, env, encoding: "utf8" };
const origins = ["human", "delegated", "inferred", "autonomous"];
const labels = ["人类", "模型受托", "模型推导", "模型自主"];
const run = (...args) => execFileSync(dt, ["-p", project, ...args], options);

function ready(server) {
  return new Promise((resolve, reject) => {
    let log = "";
    const timer = setTimeout(
      () => reject(new Error(log || "No server startup message")),
      15000,
    );
    server.once("error", reject);
    server.once("exit", () => {
      clearTimeout(timer);
      reject(new Error(log));
    });
    server.stderr.on("data", (s) => {
      log += s;
      const address = log.match(/http:\/\/127\.0\.0\.1:\d+/);
      if (address) {
        clearTimeout(timer);
        resolve(address[0]);
      }
    });
  });
}

async function test() {
  let browser, page;
  const servers = [];
  const serve = (dir) => {
    const server = spawn(dt, ["-p", dir, "serve", "--port", "0"], {
      ...options,
      stdio: ["ignore", "ignore", "pipe"],
    });
    servers.push(server);
    return ready(server);
  };
  const errors = [];
  const screenshot = (label) =>
    page.screenshot({
      path: path.join(images, "browser-" + label + ".png"),
      animations: "disabled",
    });
  try {
    fs.mkdirSync(images, { recursive: true });
    execFileSync(
      path.join(root, ".venv/bin/python"),
      ["tests/demo.py", folder],
      options,
    );
    const sha = execFileSync(
      "git",
      ["-C", project, "rev-parse", "HEAD"],
      options,
    ).trim();
    run("import", "--sessions", path.join(folder, "sessions"));
    run("bind", "D003", sha);
    fs.mkdirSync(other);
    const logs = path.join(folder, "other-sessions");
    fs.mkdirSync(logs);
    const messages = [
      { type: "session_meta", payload: { cwd: other, id: "isolated-demo" } },
      {
        type: "response_item",
        timestamp: "2026-02-21T00:00:00Z",
        payload: {
          type: "message",
          role: "assistant",
          content: [{ type: "output_text", text: "建议使用暗色主题。" }],
        },
      },
      {
        type: "response_item",
        timestamp: "2026-02-21T00:01:00Z",
        payload: {
          type: "message",
          role: "user",
          content: [{ type: "input_text", text: "同意。" }],
        },
      },
    ];
    fs.writeFileSync(
      path.join(logs, "other.jsonl"),
      messages.map((m) => JSON.stringify(m)).join("\n") + "\n",
    );
    execFileSync(dt, ["-p", other, "import", "--sessions", logs], options);
    fs.mkdirSync(emptyProject);
    const [address, second, empty] = await Promise.all([
      serve(project),
      serve(other),
      serve(emptyProject),
    ]);
    assert.notEqual(address, second);
    for (const [url, dir, n] of [
      [address, project, 6],
      [second, other, 1],
      [empty, emptyProject, 0],
    ]) {
      assert.equal((await fetch(url + "/api/projects")).status, 404);
      const response = await fetch(url + "/api/data");
      assert.equal(response.status, 200);
      const data = await response.json();
      assert.equal(data.project, path.basename(dir));
      assert.equal(data.decisions.length, n);
      for (const d of data.decisions) {
        assert.ok(origins.includes(d.origin));
        assert.equal(d.status, "active");
        assert.doesNotMatch(d.title, /云端备份/);
      }
      if (dir === project) {
        assert.deepEqual(data.stats.origins, {
          human: 2,
          delegated: 2,
          inferred: 1,
          autonomous: 1,
        });
        assert.ok(!data.tree.some((row) => row.id === "D007"));
      }
      assert.equal(JSON.stringify(data).includes("暗色主题"), dir === other);
    }
    browser = await chromium
      .launch({ channel: "chrome" })
      .catch(() => chromium.launch());
    page = await browser.newPage({
      viewport: { width: 1500, height: 960 },
      timezoneId: "UTC",
    });
    page.setDefaultTimeout(6000);
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("response", (r) => {
      if (r.status() >= 400 && r.url().includes("/api/"))
        errors.push(r.url() + " " + r.status());
    });

    await page.route("**/*", (route) => {
      const url = new URL(route.request().url());
      if (
        url.protocol === "file:" ||
        [address, second, empty].includes(url.origin)
      )
        return route.continue();
      errors.push("Unexpected external request");
      return route.abort();
    });
    const tree = page.locator(".decision-tree");
    const node = (id) => tree.locator('.tree-row[data-id="' + id + '"]');
    async function checkRecordedOnly() {
      // Include hidden select options; the quoted source text can still contain suggestions.
      assert.doesNotMatch(
        await page.locator("#root").textContent(),
        /待核实|待复核|提议中|确认采纳|推测|D007/,
      );
      assert.equal(await page.locator('[data-node="D007"]').count(), 0);
      assert.doesNotMatch(
        await page.locator(".workspace").innerText(),
        /云端备份/,
      );
    }
    async function checkTree(n) {
      await tree.locator(".tree-root").waitFor();
      await checkRecordedOnly();
      assert.equal(await tree.count(), 1);
      assert.deepEqual(
        await page
          .getByLabel("来源", { exact: true })
          .locator("option")
          .allTextContents(),
        ["全部来源", ...labels],
      );
      assert.equal(await page.locator(".source button").count(), 4);
      if (n === 6) {
        assert.deepEqual(
          (await tree.locator(".tree-origin").allTextContents()).sort(),
          [...labels, "人类", "模型受托"].sort(),
        );
      }
      assert.equal(await tree.locator(".tree-root").count(), 1);
      assert.equal(await page.locator("header select").count(), 0);
      assert.equal(await page.getByLabel("项目", { exact: true }).count(), 0);
      const ids = await tree
        .locator(".tree-row[data-id]")
        .evaluateAll((rows) => rows.map((row) => row.dataset.id));
      assert.deepEqual(
        ids.sort(),
        Array.from(
          { length: n },
          (_, i) => "D" + String(i + 1).padStart(3, "0"),
        ),
      );
      const text = await tree.innerText();
      if (n) assert.ok(text.includes("└──"));
      if (n > 1) assert.ok(text.includes("├──"));
    }
    const nav = (text) =>
      page.locator("nav button").filter({ hasText: text }).click();
    const entry = (text) =>
      page.locator("button.entry").filter({ hasText: text });
    const detail = page.locator(".inspector");
    const open = (id) =>
      detail
        .locator("code")
        .filter({ hasText: new RegExp("^" + id + "$") })
        .first()
        .waitFor();
    const waitCount = (n) =>
      page
        .locator("h1 small")
        .filter({ hasText: new RegExp("^" + n + "$") })
        .waitFor();

    async function checkEmpty() {
      await waitCount(0);
      await checkTree(0);
      await page.getByText("暂无决策", { exact: true }).waitFor();
      assert.equal(await tree.getByText("全部展开").isDisabled(), true);
      assert.equal(await tree.getByText("全部折叠").isDisabled(), true);
      assert.equal(await detail.count(), 0);
    }
    async function checkSearch() {
      const field = page.getByRole("searchbox");
      await field.fill("D003");
      await field.press("Enter");
      await waitCount(1);
      await node("D003").waitFor();
      const parent = tree.locator('.tree-context[data-id="D001"]');
      await parent.waitFor();
      assert.equal(await tree.locator(".tree-root").count(), 1);
      assert.equal(await tree.locator(".tree-row").count(), 1);
      await parent.click();
      await waitCount(6);
      await open("D001");
      assert.equal(await field.inputValue(), "");
      // Several rows refer to D001 as their parent. Offline search must not
      // match hidden relation metadata or show those rows as direct hits.
      await field.fill("D001");
      await field.press("Enter");
      await waitCount(1);
      await node("D001").waitFor();
      assert.equal(await tree.locator(".tree-row").count(), 1);
      await field.fill("nothing-matches-this-synthetic-search");
      await field.press("Enter");
      await page.getByText("没有匹配的决策").waitFor();
      await checkTree(0);
      await page.getByText("清空筛选").click();
      await waitCount(6);
    }
    async function checkMobile() {
      await page.setViewportSize({ width: 360, height: 740 });
      await detail.waitFor({ state: "detached" });
      await checkTree(6);
      assert.equal(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
        true,
      );
      await node("D003").click();
      await open("D003");
      await detail.getByLabel("关闭详情").click();
      await detail.waitFor({ state: "detached" });
      await page.setViewportSize({ width: 1500, height: 960 });
    }
    await page.goto(empty);
    await checkEmpty();
    await nav("决策统计");
    await page.getByText("来源分布 · 0").waitFor();
    assert.deepEqual(await page.locator(".metrics b").allTextContents(), [
      "—",
      "—",
      "—",
      "—",
    ]);
    await page.goto(second);
    await waitCount(1);
    await checkTree(1);
    assert.match(await node("D001").innerText(), /暗色主题/);
    await node("D001").click();
    await open("D001");
    await detail
      .locator(".history")
      .getByText(/选定方案/)
      .waitFor();
    assert.doesNotMatch(await detail.innerText(), /未知|\baccept\b/);
    await nav("时间线");
    await entry(/D001.*选定方案/s).waitFor();
    assert.equal(await entry("D001").count(), 1);
    // Simulate a background import while the original project tree is cached.
    await nav("决策树");
    fs.appendFileSync(
      path.join(logs, "other.jsonl"),
      JSON.stringify({
        type: "response_item",
        timestamp: "2026-02-21T01:00:00Z",
        payload: {
          type: "message",
          role: "user",
          content: [{ type: "input_text", text: "请添加全文检索。" }],
        },
      }) + "\n",
    );
    execFileSync(dt, ["-p", other, "import", "--sessions", logs], options);
    await page.getByRole("searchbox").fill("全文检索");
    await page.getByRole("searchbox").press("Enter");
    await node("D002").waitFor();
    await waitCount(1);
    await page.getByText("重置", { exact: true }).click();
    await waitCount(2);
    await checkTree(2);

    await page.goto(address);
    await waitCount(6);
    await checkTree(6);
    await checkMobile();
    await checkSearch();
    assert.doesNotMatch(await tree.innerText(), /暗色主题/);
    await node("D003").waitFor();
    await page.getByLabel("折叠D001").click();
    await node("D003").waitFor({ state: "detached" });
    await page.getByLabel("展开D001").click();
    await node("D003").click();
    await open("D003");
    const quote = detail
      .locator("article.quote")
      .filter({ hasText: "我选择 SQLite 作为本地数据库。" });
    await quote.getByText("查看原文与定位").click();
    assert.match(await quote.locator(".locator").innerText(), /demo\.jsonl#L5/);
    await quote.getByText("查看前后对话").click();
    await quote
      .locator(".thread .here")
      .getByText("我选择 SQLite 作为本地数据库。")
      .waitFor();
    await quote
      .locator(".thread")
      .getByText("为了离线使用，需要本地持久化。")
      .waitFor();
    await quote.getByText("收起上下文").click();
    await checkTree(6);
    await screenshot("graph");
    await quote.getByText("在时间线查看此会话").click();
    await entry(/D003.*实施/s).click();
    await open("D003");
    assert.equal(
      await page.getByLabel("会话", { exact: true }).inputValue(),
      "demo-notes",
    );
    await checkRecordedOnly();
    await screenshot("timeline");
    await page.locator('input[type="datetime-local"]').fill("2026-02-20T08:01");
    await waitCount(2);
    assert.equal(await entry("D003").count(), 0);
    await entry("D001").first().click();
    const historical = detail.locator(".quote").first();
    await historical.getByText("查看原文与定位").click();
    const pastResponse = page.waitForResponse((r) =>
      r.url().includes("/api/evidence?"),
    );
    await historical.getByText("查看前后对话").click();
    const response = await pastResponse;
    assert.equal(
      new URL(response.url()).searchParams.get("at"),
      "2026-02-20T08:01",
    );
    const past = (await response.json()).events;
    assert.ok(past.length > 0);
    assert.ok(
      past.every((e) => Date.parse(e.at) <= Date.parse("2026-02-20T08:01:00Z")),
    );

    await nav("代码溯源");
    const search = page.getByRole("searchbox");
    await search.fill("src/db.py:2");
    await search.press("Enter");
    await detail.getByText(sha, { exact: true }).waitFor();
    await waitCount(1);
    await entry("D003").click();
    await open("D003");
    await checkRecordedOnly();
    await screenshot("blame");
    await detail.locator("button.link").filter({ hasText: "D001" }).click();
    await open("D001");
    await detail
      .locator("article.quote")
      .filter({ hasText: "支持离线使用" })
      .getByText("查看原文与定位")
      .click();
    assert.match(
      await detail.locator(".locator").innerText(),
      /demo\.jsonl#L3/,
    );
    await detail.locator("button.link").filter({ hasText: "D003" }).click();
    await open("D003");
    await detail
      .locator("button.link")
      .filter({ hasText: "src/db.py" })
      .click();
    await entry("D003").waitFor();
    assert.equal(await search.inputValue(), "src/db.py");

    await nav("决策树");
    await page.getByLabel("来源", { exact: true }).selectOption("delegated");
    await waitCount(2);
    await node("D004").waitFor();
    assert.equal(await node("D001").count(), 0);
    await tree.locator(".tree-context").filter({ hasText: "D001" }).waitFor();
    assert.equal(await tree.locator(".tree-row").count(), 2);
    await page.getByLabel("来源", { exact: true }).selectOption("");
    await waitCount(6);
    await page.getByRole("checkbox").check();
    await waitCount(4);
    assert.equal(await node("D007").count(), 0);
    await nav("决策复核");
    await entry("D004").click();
    await open("D004");
    await detail.getByText("提议者", { exact: true }).waitFor();
    const actions = page.getByLabel("复核操作");
    assert.deepEqual(await actions.locator("option").allTextContents(), [
      "复核决策…",
      "确认",
      "纠正归属",
      "驳回",
      "补充理由",
      "标记替代",
      "绑定提交",
    ]);
    await actions.selectOption("correct");
    assert.deepEqual(
      await page.getByLabel("纠正为").locator("option").allTextContents(),
      labels,
    );
    await checkRecordedOnly();
    await actions.selectOption("confirm");
    await detail.locator("textarea").fill("Demo review");
    const saved = page.waitForResponse(
      (r) => r.url().includes("/api/review") && r.request().method() === "POST",
    );
    await detail.getByText("保存", { exact: true }).click();
    assert.equal((await saved).status(), 200);
    await entry("D004").waitFor({ state: "detached" });
    await nav("决策树");
    await node("D004").click();
    await detail.locator(".history").getByText("Demo review").waitFor();
    assert.equal(JSON.parse(run("show", "D004", "--json")).review, "confirmed");
    assert.equal(JSON.parse(run("show", "D004", "--json")).origin, "delegated");
    await checkRecordedOnly();
    await screenshot("review");
    await nav("决策统计");
    await page.getByText("来源分布 · 6").waitFor();
    await page.getByText("模块分布").waitFor();
    await checkRecordedOnly();
    assert.deepEqual(await page.locator(".metrics small").allTextContents(), [
      "人类占比",
      "模型补充占比",
      "自主决策复核率",
      "证据覆盖率",
    ]);
    assert.deepEqual(await page.locator(".metrics b").allTextContents(), [
      "33%",
      "67%",
      "0%",
      "100%",
    ]);
    assert.deepEqual(
      await page.locator(".stats section .chips span").allTextContents(),
      ["人类 2", "模型受托 2", "模型推导 1", "模型自主 1"],
    );
    await screenshot("stats");

    const file = path.join(folder, "snapshot.html");
    run("export", "html", "-o", file);
    const emptyFile = path.join(folder, "empty.html");
    execFileSync(
      dt,
      ["-p", emptyProject, "export", "html", "-o", emptyFile],
      options,
    );
    await page.context().setOffline(true);
    await page.goto(pathToFileURL(emptyFile).href);
    await checkEmpty();
    await page.goto(pathToFileURL(file).href);
    await page.getByText("离线快照").waitFor();
    await checkMobile();
    await checkSearch();
    await checkTree(6);
    await node("D003").click();
    await open("D003");
    assert.equal(await page.locator(".actions").count(), 0);
    assert.equal(await page.locator(".locator").count(), 0);
    const offlineHTML = fs.readFileSync(file, "utf8");
    for (const value of [
      folder,
      "demo-notes",
      "src/db.py",
      sha,
      "Demo review",
      "SQLite",
      "云端备份",
    ]) {
      assert.ok(
        !offlineHTML.includes(value),
        "Share output contains a private field",
      );
    }
    await screenshot("offline");
    assert.deepEqual(errors, []);
    console.log(
      "PASS",
      browser.version(),
      "project isolation, empty tree, mobile, filtered ancestors, tree, provenance, timeline, blame, filters, review, stats, offline",
    );
  } catch (err) {
    if (page) await screenshot("failure").catch(() => {});
    console.error(errors);
    throw err;
  } finally {
    if (browser) await browser.close().catch(() => {});
    await Promise.all(
      servers.map(async (server) => {
        if (!server.pid || server.exitCode !== null || server.signalCode)
          return;
        const exited = once(server, "exit");
        server.kill("SIGTERM");
        await exited;
      }),
    );
    fs.rmSync(folder, { recursive: true, force: true });
  }
}

test().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
