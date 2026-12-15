/* Check navigation in the production build.

Run after npm run build with Chromium installed. Isolated API fixtures keep
these checks independent of real user data.
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, extname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const uiRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(uiRoot, "dist");
const pageCases = [
  ["Landing", "/", "Turn long videos into short clips"],
  ["Dashboard", "/app", "Dashboard"],
  ["Inbox", "/app/inbox", "Inbox"],
  ["Library", "/app/library", "Library"],
  ["LiveConsole", "/app/live-console", "Live Channels"],
  ["Discover", "/app/discover", "Live now"],
  ["Campaigns", "/app/campaigns", "Campaigns"],
  ["Creators", "/app/creators", "Creators"],
  ["Studio", "/app/studio", "Editor & Styles"],
  ["Scheduler", "/app/autopilot", "Scheduler"],
  ["Scheduler", "/app/scheduler", "Scheduler"],
  ["Settings", "/app/settings", "Settings"],
  ["admin", "/admin", "Admin Panel"],
  ["Login", "/login"],
  ["Signup", "/signup"],
  ["Reset", "/reset"],
  ["Reset", "/reset?token=test-token"],
  ["Legal", "/privacy", "Privacy Policy"],
  ["Legal", "/terms", "Terms of Service"],
  ["Legal", "/acceptable-use", "Acceptable Use Policy"],
  ["Legal", "/cookie", "Cookie Policy"],
  ["Legal", "/dmca", "DMCA Notice"],
  ["Legal", "/data-deletion", "Data Deletion Request"],
  ["NotFound", "/app/unknown", "404"],
  ["NotFound", "/unknown", "404"],
];
const redirectCases = [
  [null, "/app/live?streamId=smoke-live", "/app/live-console?streamId=smoke-live"],
  ["Logout", "/logout", "/login"],
  [null, "/app/dashboard?ref=smoke#recent", "/app?ref=smoke#recent"],
  [null, "/app/settings/apps?connected=youtube", "/app/settings?connected=youtube#apps-title"],
  [null, "/app/styles", "/app/studio?tab=styles"],
  [null, "/app/styles?job=smoke-job&ref=old#preview", "/app/studio?job=smoke-job&ref=old&tab=styles#preview"],
];
const routedPages = [...new Set([...pageCases, ...redirectCases].map(([module]) => module).filter(Boolean))];
const sourcePages = (await readdir(join(uiRoot, "src", "pages")))
  .filter((name) => name.endsWith(".tsx") && !name.endsWith(".test.tsx"))
  .map((name) => name.slice(0, -4)).sort();
assert.deepEqual(sourcePages, [...routedPages].sort(), "Every page module must have browser route coverage.");
console.log(`PASS page inventory: ${routedPages.length} routed modules`);
const browserPath = process.env.CHROMIUM_PATH || [
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome",
  "/usr/bin/chromium",
  // Ubuntu's chromium-browser is a snap stub that exits immediately when the
  // snap is unavailable, so only use it as a last resort.
  "/usr/bin/chromium-browser",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].find(existsSync);
assert(browserPath, "Set CHROMIUM_PATH to an installed Chromium browser executable.");
assert(existsSync(join(dist, "index.html")), "Run npm run build first.");
const pause = (ms) => new Promise((done) => setTimeout(done, ms));
const requests = [];
const inFlightRequests = new Map();
let failChunk = "";
let delayChunk = "";
let scheduleUnavailable = false;
let templatesUnavailable = false;
let templateSequence = 0;
const mutations = [];
const sampleLook = {
  cap: { show: true, anim: "pop", font: "Poppins ExtraBold", color: "FFFFFF", hi: "00F0FF", key: "FFFFFF", outline: 7, shadow: 0, size: 132, per: 3, upper: true, pop: 112, y: 72, bg: false, bgc: "000000" },
  hook: { show: true, y: 16, font: "Poppins ExtraBold", color: "14100E", bg: true, bgc: "FFFFFF", outline: 0, size: 96, upper: false },
  cam: null, cam_style: { r: 12, bw: 0, bc: "FFFFFF" }, cam_src: null, game_src: null, layout: "blur",
};
const ai = { ready: false, has_key: false, provider: "custom", model: "", models: [], base_url: "", key_hint: "", providers: [{ id: "custom", label: "Custom", models: "" }] };
const fixtures = {
  "/api/status": {
    user: { is_admin: true }, connect: { youtube: true, instagram: true, tiktok: true },
    features: { discover: true, campaigns: true }, ai, speech: { en: { state: "ready" } }, styles: {}, layouts: {},
  },
  "/api/accounts": [],
  "/api/ai/usage": { usage: [] },
  "/api/jobs": [], "/api/inbox": { clips: [] }, "/api/sync": { v: "1" },
  "/api/library": { clips: [], unaddressableCount: 0 },
  "/api/creator-profiles": [],
  "/api/schedule": { items: [], nextCursor: null, capabilities: { platforms: [], accounts: [] } }, "/api/creators": [], "/api/ai": ai,
  "/api/apps": Object.fromEntries(["youtube", "instagram", "tiktok"].map((platform) => [platform, { ready: false, id_label: "Client ID", secret_label: "Client secret", id_hint: "", redirect: "/oauth/callback", https: false, from_dashboard: false }])),
  "/api/campaigns": { campaigns: [], source: "own", own: 0, public: false },
  "/api/discover/live": { streams: [], langs: { en: "English" }, notes: [] },
  "/api/discover/famous": { streamers: [], groups: {}, max_live: 0 },
  "/api/templates": { templates: [], default: "", fonts: {}, em: {}, hk: {}, anims: [], layouts: {}, hq: false },
  "/api/admin/overview": { users: [], stats: {} },
  "/api/storage": { path: "Smoke test fixture", free_gb: 100, used_gb: 0, can_open: false },
  "/api/speech": { models: [] },
  "/api/public": { accounts: true },
};
const legalTitles = { privacy: "Privacy Policy", terms: "Terms of Service", "acceptable-use": "Acceptable Use Policy", cookie: "Cookie Policy", dmca: "DMCA Notice", "data-deletion": "Data Deletion Request" };
const mime = { ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".html": "text/html" };
const server = createServer(async (req, res) => {
  try {
    const path = new URL(req.url, "http://localhost").pathname;
    requests.push(path);
    if (path === "/app/library" || /^\/assets\/Library-.*\.js$/.test(path)) {
      console.log(`${new Date().toISOString()} HTTP ${req.method} ${req.url}`);
    }
    res.setHeader("Cache-Control", "no-store");
    if (path.startsWith("/api/")) {
      res.setHeader("Content-Type", "application/json");
      let data = fixtures[path];
      let body = {};
      if (req.method !== "GET") {
        const chunks = [];
        for await (const chunk of req) chunks.push(chunk);
        body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
        mutations.push({ path, method: req.method, body });
      }
      if (path === "/api/templates" && req.method === "POST") {
        fixtures[path] = { ...fixtures[path], templates: [...fixtures[path].templates, { id: "smoke-style-" + ++templateSequence, name: body.name, look: body.look }] };
        data = fixtures[path];
      }
      const templateMatch = path.match(/^\/api\/templates\/([^/]+)(\/default)?$/);
      if (templateMatch) {
        const [, id, defaultAction] = templateMatch;
        const pack = fixtures["/api/templates"];
        if (defaultAction && req.method === "POST") {
          fixtures["/api/templates"] = { ...pack, default: id };
        } else if (req.method === "PUT") {
          fixtures["/api/templates"] = { ...pack, templates: pack.templates.map((row) => row.id === id ? { ...row, name: body.name, look: body.look } : row) };
        } else if (req.method === "DELETE") {
          fixtures["/api/templates"] = { ...pack, default: pack.default === id ? "bounce" : pack.default, templates: pack.templates.filter((row) => row.id !== id) };
        }
        data = fixtures["/api/templates"];
      }
      if (path === "/api/jobs/smoke-job/clips/clip-one" && req.method === "PATCH") {
        const job = fixtures["/api/jobs/smoke-job"];
        job.clips[0] = { ...job.clips[0], ...body };
        data = job;
      }
      if (path.endsWith("/post") && req.method === "POST") {
        data = { deliveries: [], requestedCount: body.accountIds?.length ?? 0, createdCount: 1, replayedCount: 0, queuedCount: 1, pendingReviewCount: 0 };
      }
      if (path === "/api/schedule" && req.method === "POST") {
        const item = {
          id: "delivery-one",
          jobId: body.jobId,
          clipId: body.clipId,
          clipVersion: body.expectedClipVersion,
          accountId: body.accountIds[0],
          platform: "youtube",
          state: "scheduled",
          scheduledFor: body.scheduledFor,
          publishedAt: null,
          decision: { allowed: true, code: "ALLOWED", message: "Ready to post." },
          replayed: false,
        };
        fixtures[path] = { ...fixtures[path], items: [item] };
        data = { items: [item], createdCount: 1, replayedCount: 0 };
      }
      if (path === "/api/schedule/delivery-review/approve" && req.method === "POST") {
        const items = fixtures["/api/schedule"].items.map((item) =>
          item.id === "delivery-review" ? { ...item, state: "scheduled" } : item,
        );
        fixtures["/api/schedule"] = { ...fixtures["/api/schedule"], items };
        data = items.find((item) => item.id === "delivery-review");
      }
      if (path === "/api/schedule/delivery-one" && req.method === "PATCH") {
        const items = fixtures["/api/schedule"].items.map((item) =>
          item.id === "delivery-one" ? { ...item, scheduledFor: body.scheduledFor } : item,
        );
        fixtures["/api/schedule"] = { ...fixtures["/api/schedule"], items };
        data = items.find((item) => item.id === "delivery-one");
      }
      if (path === "/api/schedule/delivery-one" && req.method === "DELETE") {
        fixtures["/api/schedule"] = {
          ...fixtures["/api/schedule"],
          items: fixtures["/api/schedule"].items.map((item) =>
            item.id === "delivery-one" ? { ...item, state: "cancelled" } : item,
          ),
        };
        res.writeHead(204).end();
        return;
      }
      if (path === "/api/templates" && templatesUnavailable) {
        res.writeHead(503).end(JSON.stringify({ detail: "Styles are temporarily unavailable." }));
        return;
      }
      if (path === "/api/auth/logout" && req.method === "POST") data = { ok: true };
      if (path.startsWith("/api/legal/")) {
        const page = path.split("/").at(-1);
        data = { page, title: legalTitles[page], desc: "Test policy", contact: "Test contact", name: "ClipGrid", site: "http://localhost", law: "Test jurisdiction" };
      }
      if (path === "/api/live/streams/smoke-live/status") data = { jobId: "smoke-live", state: "recording", isRecording: true, observedAt: new Date().toISOString(), elapsedSeconds: 120, bufferSeconds: 120, analysisEveryMin: 3, pendingClips: 0, level: [], chat: [], checks: 1, skipped: 0, tokens: 0, words: 0, verdicts: [{ t: 1, result: "clip", score: 90, clip_id: "smoke-clip" }], manualRequests: [{ requestId: "smoke-req", seconds: 30, state: "completed", clipId: "smoke-clip", error: null }], limits: { maxClipSeconds: 60, analysisEveryMinOptions: [1, 3, 5, 10] } };
      if (data === undefined || (path === "/api/schedule" && scheduleUnavailable)) {
        res.statusCode = 404;
        data = { detail: "Not Found" };
      }
      res.end(JSON.stringify(data));
      return;
    }
    if (failChunk && path.startsWith(`/assets/${failChunk}`) && path.endsWith(".js")) {
      res.writeHead(503).end("Test chunk failure");
      return;
    }
    if (delayChunk && path.startsWith(`/assets/${delayChunk}`) && path.endsWith(".js")) await pause(900);
    let file = resolve(dist, `.${decodeURIComponent(path)}`);
    if (file !== dist && !file.startsWith(`${dist}${sep}`)) { res.writeHead(403).end(); return; }
    if (!extname(path)) file = join(dist, "index.html");
    res.setHeader("Content-Type", mime[extname(file)] || "application/octet-stream");
    res.end(await readFile(file));
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((done) => server.listen(0, "127.0.0.1", done));
const origin = `http://127.0.0.1:${server.address().port}`;
const profile = await mkdtemp(join(tmpdir(), "clipgrid-ui-smoke-"));
let browser;
let socket;
let browserOutput = "";
const pending = new Map();
let nextId = 0;
const exceptions = [];
const consoleErrors = [];
let lastKnownLocation = "unknown";
class CdpTimeout extends Error {}
function send(method, params = {}, limit = method === "Page.navigate" ? 60000 : 10000) {
  const id = ++nextId;
  return new Promise((accept, reject) => {
    const timer = setTimeout(() => {
      const pendingMethods = [...pending.values()].map((call) => call.method);
      pending.delete(id);
      const lastUrl = params.url || pendingNavigationUrl || "none";
      const inFlight = [...inFlightRequests.values()].map((request) => `${request.url} (${request.type})`).slice(-20);
      reject(new CdpTimeout(`CDP timeout: ${method} (url=${lastUrl}, location=${lastKnownLocation}, pending CDP methods=${JSON.stringify(pendingMethods)}, recent requests=${JSON.stringify(requests.slice(-10))}, in-flight requests=${JSON.stringify(inFlight)}, console errors=${JSON.stringify(consoleErrors.slice(-10))}, browser exit=${browser?.exitCode}, output=${browserOutput.trim().slice(-500) || "none"})`));
    }, limit);
    pending.set(id, { method, accept, reject, timer });
    socket.send(JSON.stringify({ id, method, params }));
  });
}
let pendingNavigationUrl = "";
let lastMainFrame;
const jsExpressionEscapeMap = {
  "<": "\\u003C",
  ">": "\\u003E",
  "/": "\\u002F",
  "\\": "\\\\",
  "\b": "\\b",
  "\f": "\\f",
  "\n": "\\n",
  "\r": "\\r",
  "\t": "\\t",
  "\0": "\\0",
  "\u2028": "\\u2028",
  "\u2029": "\\u2029",
};
function serializeForJsExpression(value) {
  return JSON.stringify(value).replace(/[<>/\\\b\f\n\r\t\0\u2028\u2029]/g, (char) => jsExpressionEscapeMap[char]);
}
async function evaluate(expression) {
  const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? result.exceptionDetails.text);
  return result.result.value;
}
async function until(expression, label) {
  const started = Date.now();
  for (let attempt = 0; attempt < 150; attempt++) {
    try {
      // Page.navigate can return before the new document has a body.
      const state = await evaluate(`(() => ({ matched: Boolean(document.body && (${expression})), href: location.href }))()`);
      lastKnownLocation = state.href;
      if (state.matched) {
        console.log(`WAIT ${label} ${Date.now() - started}ms`);
        return;
      }
    } catch (error) {
      throw new Error(`Evaluation failed while waiting for ${label} after ${Date.now() - started}ms; last location=${lastKnownLocation}; console errors=${JSON.stringify(consoleErrors.slice(-10))}; ${error.message}`);
    }
    await pause(100);
  }
  let page = "unavailable";
  try {
    page = await evaluate("document.body.innerText.slice(0, 800)");
    lastKnownLocation = await evaluate("location.href");
  } catch (error) {
    page = `unavailable (${error.message})`;
  }
  throw new Error(`Timed out: ${label} after ${Date.now() - started}ms; location=${lastKnownLocation}; page=${page}; console errors=${JSON.stringify(consoleErrors.slice(-10))}`);
}
async function waitForPage(path, heading) {
  await until(`location.pathname === ${serializeForJsExpression(path.split(/[?#]/)[0])} && Array.from(document.querySelectorAll('h1,h2')).some(el => ${heading ? `el.textContent.includes(${serializeForJsExpression(heading)})` : "el.textContent.trim()"}) && !document.body.innerText.includes('This page could not load')`, path);
  assert.equal(exceptions.length, 0, `Uncaught exception at ${path}: ${exceptions.join("; ")}`);
  console.log(`PASS ${path}`);
}
async function navigate(path, heading) {
  exceptions.length = 0;
  pendingNavigationUrl = origin + path;
  try {
    for (let attempt = 1; attempt <= 2; attempt++) {
      const started = Date.now();
      const previousFrame = lastMainFrame;
      console.log(`${new Date().toISOString()} NAV ${path} Page.navigate attempt ${attempt} from ${lastKnownLocation}`);
      try {
        const result = await send("Page.navigate", { url: pendingNavigationUrl }, attempt === 1 ? 10000 : 60000);
        console.log(`${new Date().toISOString()} NAV ${path} Page.navigate ${Date.now() - started}ms`);
        if (result.errorText) throw new Error(`Navigation failed for ${path}: ${result.errorText}`);
        break;
      } catch (error) {
        if (!(error instanceof CdpTimeout) || browser.exitCode !== null || browser.signalCode !== null || socket.readyState !== WebSocket.OPEN) throw error;
        // A previous Library document can have the same pathname but different filters.
        if (lastMainFrame !== previousFrame && lastMainFrame.url === pendingNavigationUrl) {
          console.warn(`${new Date().toISOString()} Page.navigate timed out after the renderer reached ${path}; continuing with page verification`);
          break;
        }
        if (attempt === 2) throw error;
        console.warn(`${new Date().toISOString()} Retrying once: ${error.message}`);
      }
    }
    await waitForPage(path, heading);
  } finally {
    pendingNavigationUrl = "";
  }
}
async function fill(selector, value) {
  await evaluate("(() => { const el = document.querySelector(" + JSON.stringify(selector) + "); const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype; Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, " + JSON.stringify(value) + "); el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true })); })()");
}
async function clickButton(label, scope = "body") {
  await evaluate("(() => { const root = document.querySelector(" + JSON.stringify(scope) + "); const button = Array.from(root.querySelectorAll('button')).find(el => el.textContent.trim() === " + JSON.stringify(label) + "); if (!button || button.disabled) throw new Error('Button unavailable: ' + " + JSON.stringify(label) + "); button.click(); })()");
}
async function pressKey(key, code, keyCode) {
  await send("Input.dispatchKeyEvent", { type: "keyDown", key, code, windowsVirtualKeyCode: keyCode, ...(key === "Enter" ? { text: "\r", unmodifiedText: "\r" } : {}) });
  await send("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: keyCode });
}
async function checkDiscoveryLayouts(mobile) {
  const pages = pageCases.filter(([name]) => name === "Discover" || name === "Campaigns");
  const layouts = new Map();
  async function settledLayout(path) {
    // The heading mounts before the fixture resolves. Skeletons can add a scrollbar to main.
    const ready = path === "/app/discover"
      ? '.discover-page [aria-labelledby="live-list-title"] .discover-empty'
      : ".campaigns-page .campaign-empty";
    await until(`document.querySelector('main ${ready}') &&
      document.querySelector('.sidebar:not(.open)')?.getAnimations().length === 0 &&
      !document.querySelector('.scrim.show')`, `${path} loaded with drawer closed`);
    const layout = await evaluate(`(async () => {
      await document.fonts.ready;
      const main = document.querySelector('main');
      let previous, stable = 0;
      for (let frame = 0; frame < 120; frame++) {
        await new Promise(requestAnimationFrame);
        const page = main.querySelector('.page');
        const heading = page.querySelector('h1');
        const sample = {
          pane: main.clientWidth, scrollbar: main.offsetWidth - main.clientWidth,
          page: page.offsetWidth, left: heading.offsetLeft - page.offsetLeft,
          width: heading.offsetWidth, height: heading.offsetHeight,
        };
        const key = JSON.stringify([sample, main.scrollHeight, main.clientHeight]);
        stable = key === previous ? stable + 1 : 0;
        if (stable >= 2) return sample;
        previous = key;
      }
    })()`);
    assert(layout?.width > 0 && layout.height > 0, `${path} heading missing or layout unstable`);
    assert.equal(exceptions.length, 0, exceptions.join("; "));
    console.log(`LAYOUT ${path} ${JSON.stringify(layout)}`);
    return layout;
  }
  for (const [, path, heading] of pages) {
    await navigate(path, heading);
    layouts.set(path, await settledLayout(path));
  }
  for (const [, path, heading] of pages) {
    if (mobile) {
      await evaluate("document.querySelector('.menu-btn').click()");
      await until("document.querySelector('.sidebar.open')?.getAnimations().length === 0", "mobile drawer opens");
    }
    await evaluate(`document.querySelector('a.nav-link[href="${path}"]').click()`);
    await waitForPage(path, heading);
    assert.deepEqual(await settledLayout(path), layouts.get(path), path);
    await screenshot(`${path.split('/').pop()}-${mobile ? 'mobile' : 'desktop'}`);
  }
  console.log(`PASS Discover and Campaigns in both orders on ${mobile ? 'mobile' : 'desktop'}`);
}

async function screenshot(name) {
  if (!process.env.UI_SMOKE_SCREENSHOTS) return;
  await mkdir(process.env.UI_SMOKE_SCREENSHOTS, { recursive: true });
  const image = await send("Page.captureScreenshot", { format: "png" });
  await writeFile(join(process.env.UI_SMOKE_SCREENSHOTS, `${name}.png`), Buffer.from(image.data, "base64"));
}
try {
  // Plain --headless works on old and new Chrome (--headless=new was removed
  // in newer builds); the extra flags keep Chrome alive in CI containers and
  // runners with a small /dev/shm or no usable sandbox.
  const browserEnv = { ...process.env };
  delete browserEnv.DBUS_SESSION_BUS_ADDRESS;
  browser = spawn(browserPath, ["--headless", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions", "--disable-software-rasterizer", "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "about:blank"], { stdio: ["ignore", "ignore", "pipe"], env: browserEnv });
  browser.stderr.on("data", (chunk) => { browserOutput = (browserOutput + chunk).slice(-4000); });
  browser.on("error", (error) => { browserOutput += String(error); });
  let port;
  for (let attempt = 0; attempt < 300; attempt++) {
    if (browser.exitCode !== null) break;
    try { port = (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split(/\r?\n/)[0]; break; } catch { await pause(100); }
  }
  assert(port, `Browser did not expose a debugging port (browser=${browserPath}, exit=${browser.exitCode}). Browser output: ${browserOutput.trim() || "(none)"}`);
  const targets = await fetch(`http://127.0.0.1:${port}/json/list`).then((res) => res.json());
  const target = targets.find((item) => item.type === "page");
  assert(target, "Browser did not open a page target.");
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((done, reject) => { socket.addEventListener("open", done, { once: true }); socket.addEventListener("error", reject, { once: true }); });
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    if (message.method === "Page.frameNavigated" && !message.params.frame.parentId) lastMainFrame = message.params.frame;
    if (message.method === "Page.javascriptDialogOpening") console.warn(`${new Date().toISOString()} DIALOG ${message.params.type} ${message.params.url}`);
    if (message.method === "Runtime.exceptionThrown") exceptions.push(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
    if (message.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(message.params.type)) {
      consoleErrors.push({ type: message.params.type, text: message.params.args.map((arg) => arg.value ?? arg.description ?? "").join(" ").slice(0, 500) });
    }
    if (message.method === "Network.requestWillBeSent") {
      inFlightRequests.set(message.params.requestId, { url: message.params.request.url, type: message.params.type });
    }
    if (["Network.loadingFinished", "Network.loadingFailed"].includes(message.method)) {
      inFlightRequests.delete(message.params.requestId);
    }
    const call = pending.get(message.id);
    if (!call) return;
    clearTimeout(call.timer); pending.delete(message.id);
    if (message.error) call.reject(new Error(message.error.message)); else call.accept(message.result);
  });
  await send("Page.enable"); await send("Runtime.enable"); await send("Network.enable");
  await send("Network.setCacheDisabled", { cacheDisabled: true });
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false });

  requests.length = 0;
  await navigate("/login");
  assert(!requests.some((path) => /^\/assets\/(Studio|Settings|Library|admin|Discover|Campaigns)-.*\.js$/.test(path)), "Login eagerly downloaded unrelated page chunks.");
  console.log("PASS public page loads without unrelated feature chunks");
  for (const [, path, heading] of pageCases) await navigate(path, heading);
  for (const [, path, expected] of redirectCases) {
    await send("Page.navigate", { url: origin + path });
    await until(`location.pathname + location.search + location.hash === ${serializeForJsExpression(expected)} && document.querySelector('h1,h2') !== null`, path);
    console.log(`PASS ${path} -> ${expected}`);
  }
  const emptyTemplates = fixtures["/api/templates"];
  fixtures["/api/templates"] = {
    templates: [{ id: "bounce", name: "Base style", look: structuredClone(sampleLook) }], default: "bounce",
    fonts: {}, em: {}, hk: {}, anims: ["pop", "box", "fill", "none"], layouts: { blur: "Blur", crop: "Crop" }, hq: false,
  };
  fixtures["/api/jobs/smoke-job"] = {
    id: "smoke-job", title: "Editor workflow fixture", duration: 90,
    clips: [
      { id: "clip-one", title: "A real test clip", hook: "Original hook", start: 10, end: 40, status: "done", file: "clip.mp4", template: "bounce", style: "bounce", layout: "blur", captions: true, look: structuredClone(sampleLook) },
      { id: "clip-two", title: "Second test clip", hook: "Another hook", start: 10, end: 30, status: "done", file: "second.mp4", template: "bounce", style: "bounce", layout: "blur", captions: true, look: structuredClone(sampleLook) },
    ], transcript: [],
  };
  fixtures["/api/jobs"] = [fixtures["/api/jobs/smoke-job"]];
  templatesUnavailable = true;
  await navigate("/app/studio?job=smoke-job&clip=clip-one&tab=styles", "Editor & Styles");
  await until("document.querySelector('#editor-panel-styles').innerText.includes('Styles are temporarily unavailable')", "style loading error");
  templatesUnavailable = false;
  await clickButton("Retry styles", "#editor-panel-styles");
  await until("document.querySelector('#editor-panel-styles').innerText.includes('Base style')", "styles retry");
  await until("document.querySelector('#clip-hook')?.value === 'Original hook'", "loaded clip");
  mutations.length = 0;
  const templateLoads = requests.filter((path) => path === "/api/templates").length;
  assert(!(await evaluate("Array.from(document.querySelectorAll('#editor-panel-styles button')).some(el => el.textContent.trim() === 'Delete style')")), "Built-in styles must not offer deletion.");
  await clickButton("From current clip", "#editor-panel-styles");
  await evaluate("document.querySelector('#template-captions').click(); document.querySelector('#template-uppercase').click()");
  await fill("#template-name", "Draft style");
  await fill("#template-caption-size", "160");
  await evaluate("document.querySelector('#editor-tab-clip').click()");
  await fill("#clip-hook", "Draft clip hook");
  await evaluate("document.querySelector('#editor-tab-styles').click()");
  assert.equal(await evaluate("document.querySelector('#template-name').value"), "Draft style", "Switching views lost the style draft.");
  assert.equal(await evaluate("document.querySelector('#template-caption-size').value"), "160", "Switching views lost style controls.");
  assert.equal(requests.filter((path) => path === "/api/templates").length, templateLoads, "Switching tabs reloaded the template library.");
  assert.equal(await evaluate("new URLSearchParams(location.search).get('job')"), "smoke-job", "Switching views lost job context.");
  await clickButton("Save style", "#editor-panel-styles");
  await until("document.querySelector('#editor-panel-styles').innerText.includes('Style saved.')", "create style");
  const created = fixtures["/api/templates"].templates.find((row) => row.name === "Draft style");
  assert(created, "Style was not created.");
  await fill("#template-name", "Neon story");
  await fill("#template-caption-size", "148");
  await fill("#template-layout", "crop");
  await clickButton("Save style", "#editor-panel-styles");
  await until("document.querySelector('#editor-panel-styles').innerText.includes('Style saved.') && document.querySelector('[aria-label=\"Saved style library\"]').innerText.includes('Neon story')", "edit style");
  await clickButton("Set default", "#editor-panel-styles");
  await until("document.querySelector('#editor-panel-styles').innerText.includes('Default style updated.')", "default style");
  assert.equal(fixtures["/api/templates"].default, created.id);
  assert(!mutations.some((item) => item.method === "PATCH"), "Saving/defaulting a style unexpectedly updated the clip.");
  await clickButton("Apply style to clip", "#editor-panel-styles");
  await until("!document.querySelector('#editor-panel-clip').hidden", "apply returns to the clip editor");
  assert.equal(await evaluate("document.querySelector('#clip-hook').value"), "Draft clip hook", "Applying a style discarded clip text edits.");
  assert.equal(await evaluate("document.querySelector('#clip-layout').value"), "crop", "Applying a style did not update the preview draft layout.");
  await clickButton("Update video", "#editor-panel-clip");
  await until("document.querySelector('#editor-panel-clip').innerText.includes('Making this clip again')", "update video");
  const patch = mutations.find((item) => item.method === "PATCH");
  assert.equal(patch?.body.template, created.id);
  assert.equal(patch?.body.look.cap.size, 148, "Video update lost the saved caption look.");
  assert.equal(patch?.body.look.layout, "crop");
  assert.equal(patch?.body.captions, false, "Applying a style lost the caption visibility control.");
  assert.equal(patch?.body.look.cap.upper, false, "Applying a style lost the caption casing control.");
  assert.equal(patch?.body.hook, "Draft clip hook");
  assert.equal(patch?.body.start, undefined, "Opening a clip unexpectedly changed its trim range.");
  await evaluate("document.querySelector('#editor-tab-styles').focus()");
  await pressKey("Enter", "Enter", 13);
  await until("!document.querySelector('#editor-panel-styles').hidden", "keyboard opens saved styles");
  await screenshot("editor-saved-styles");
  await clickButton("Delete style", "#editor-panel-styles");
  assert(!mutations.some((item) => item.method === "DELETE"), "Deletion did not require confirmation.");
  await clickButton("Keep style", "#editor-panel-styles");
  await clickButton("Delete style", "#editor-panel-styles");
  await clickButton("Confirm delete", "#editor-panel-styles");
  await until("document.querySelector('#editor-panel-styles').innerText.includes('Style deleted.')", "delete style");
  assert(!fixtures["/api/templates"].templates.some((row) => row.id === created.id));
  await evaluate("document.querySelector('#editor-tab-styles').focus()");
  await pressKey("ArrowLeft", "ArrowLeft", 37);
  await until("document.activeElement?.id === 'editor-tab-clip' && !document.querySelector('#editor-panel-clip').hidden", "keyboard switches workspace tabs");
  await fill("#clip-hook", "Unsaved selection test");
  await evaluate("Array.from(document.querySelectorAll('#editor-panel-clip button')).find(button => button.textContent.trim() === 'Edit' && button.parentElement?.innerText.includes('Second test clip')).focus()");
  await pressKey("Enter", "Enter", 13);
  await until("document.querySelector('[role=dialog]') !== null", "clip selection guard");
  await clickButton("Keep editing", "[role=dialog]");
  assert.equal(await evaluate("new URLSearchParams(location.search).get('clip')"), "clip-one");
  assert.equal(await evaluate("document.querySelector('#clip-hook').value"), "Unsaved selection test");
  await fill("#clip-hook", "Unsaved navigation test");
  await evaluate("document.querySelector('a.nav-link[href=\"/app/inbox\"]').click()");
  await until("document.querySelector('[role=dialog]') !== null", "unsaved-change dialog");
  await until("document.activeElement?.getAttribute('aria-label') === 'Close dialog'", "dialog initial focus");
  await evaluate("Array.from(document.querySelector('[role=dialog]').querySelectorAll('button')).at(-1).focus()");
  await pressKey("Tab", "Tab", 9);
  assert.equal(await evaluate("document.activeElement?.getAttribute('aria-label')"), "Close dialog", "Dialog focus did not wrap to its first control.");
  await pressKey("Escape", "Escape", 27);
  await until("document.querySelector('[role=dialog]') === null && location.pathname === '/app/studio'", "Escape keeps the editor open");
  await evaluate("document.querySelector('a.nav-link[href=\"/app/inbox\"]').click()");
  await until("document.querySelector('[role=dialog]') !== null", "unsaved-change dialog reopens");
  await clickButton("Keep editing", "[role=dialog]");
  assert.equal(await evaluate("location.pathname"), "/app/studio");
  await evaluate("document.querySelector('a.nav-link[href=\"/app/inbox\"]').click()");
  await until("document.querySelector('[role=dialog]') !== null", "second unsaved-change prompt");
  await clickButton("Discard changes", "[role=dialog]");
  await waitForPage("/app/inbox", "Inbox");
  console.log("PASS Editor selection/navigation guards and dialog focus, Escape, and decision behavior");
  fixtures["/api/templates"] = emptyTemplates;
  fixtures["/api/jobs"] = [];
  delete fixtures["/api/jobs/smoke-job"];

  const smokeAccount = {
    id: "smoke-youtube",
    platform: "youtube",
    displayName: "Test channel",
    publishingAvailable: true,
    reason: "",
  };
  fixtures["/api/jobs/smoke-job"] = {
    id: "smoke-job",
    title: "Posting workflow fixture",
    clips: [{ id: "clip-one", title: "Ready clip", start: 5, end: 25, status: "done", version: 7 }],
  };
  fixtures["/api/jobs"] = [fixtures["/api/jobs/smoke-job"]];
  fixtures["/api/inbox"] = {
    clips: [{
      jobId: "smoke-job",
      clipId: "clip-one",
      clipVersion: 7,
      clip: { id: "clip-one", title: "Ready clip", start: 5, end: 25, version: 7 },
      title: "Ready clip",
      score: 80,
      duration: 20,
      start: 5,
      end: 25,
    }],
  };
  fixtures["/api/library"] = {
    clips: [{ ...fixtures["/api/inbox"].clips[0], status: "done", clip: fixtures["/api/jobs/smoke-job"].clips[0] }],
    unaddressableCount: 0,
  };
  fixtures["/api/schedule"] = {
    items: [{
      id: "delivery-review",
      jobId: "smoke-job",
      clipId: "clip-one",
      clipVersion: 7,
      accountId: "smoke-youtube",
      platform: "youtube",
      state: "pending_review",
      scheduledFor: null,
      publishedAt: null,
      decision: { allowed: false, code: "REVIEW", message: "Approval required." },
      replayed: false,
    }],
    nextCursor: null,
    capabilities: {
      platforms: [{ id: "youtube", label: "YouTube", enabled: true }],
      accounts: [smokeAccount],
    },
  };
  mutations.length = 0;
  await navigate("/app/library", "Library");
  await navigate("/app/library?status=unsupported&source=youtube&ref=smoke", "Library");
  await until("!new URLSearchParams(location.search).has('status')", "unsupported library filter removal");
  assert.equal(new URLSearchParams(await evaluate("location.search")).get("source"), "youtube");
  assert.equal(new URLSearchParams(await evaluate("location.search")).get("ref"), "smoke");
  console.log("PASS Library removes unsupported filters and preserves valid URL state");

  await navigate("/app/library", "Library");
  await clickButton("Post", "article");
  await until("document.querySelector('[role=dialog] input[type=checkbox]') !== null", "Library account selection dialog");
  await evaluate("document.querySelector('[role=dialog] input[type=checkbox]').click()");
  await clickButton("Queue clips", "[role=dialog]");
  await until("document.body.innerText.includes('1 delivery queued.')", "Library post result");
  const libraryPostMutation = mutations.filter((item) => item.path.endsWith("/post")).at(-1);
  assert.equal(libraryPostMutation?.path, "/api/jobs/smoke-job/clips/clip-one/post");
  assert.deepEqual(libraryPostMutation?.body, { accountIds: ["smoke-youtube"], expectedClipVersion: 7 });
  await clickButton("Edit", "article");
  await until("location.pathname === '/app/studio' && new URLSearchParams(location.search).get('clip') === 'clip-one'", "Library exact clip Editor link");
  console.log("PASS Library posts by stable identity and opens the selected clip in Editor");

  await navigate("/app/inbox", "Inbox");
  await clickButton("Post", "article");
  await until("document.querySelector('[role=dialog] input[type=checkbox]') !== null", "account selection dialog");
  await evaluate("document.querySelector('[role=dialog] input[type=checkbox]').click()");
  await clickButton("Queue clips", "[role=dialog]");
  await until("document.body.innerText.includes('1 delivery queued.')", "post result");
  const postMutation = mutations.find((item) => item.path.endsWith("/post"));
  assert.deepEqual(postMutation?.body, { accountIds: ["smoke-youtube"], expectedClipVersion: 7 });
  console.log("PASS Inbox posts by stable clip ID, selected account, and expected version");

  await navigate("/app/scheduler", "Scheduler");
  await until("Array.from(document.querySelectorAll('article button')).some(el => el.textContent.trim() === 'Approve' && !el.disabled)", "Approve button ready");
  await clickButton("Approve", "article");
  await until("document.body.innerText.includes('Delivery approved and queued.')", "delivery approval");
  assert(mutations.some((item) => item.method === "POST" && item.path === "/api/schedule/delivery-review/approve"));
  await clickButton("Schedule clips");
  await until("document.querySelector('[role=dialog] .sch-choices input[type=checkbox]') !== null", "schedule form");
  await evaluate("document.querySelector('[role=dialog] .sch-choices input[type=checkbox]').click()");
  await evaluate("document.querySelector('[role=dialog] fieldset fieldset input[type=checkbox]').click()");
  await clickButton("Schedule (1)", "[role=dialog]");
  await until("document.body.innerText.includes('1 new delivery.')", "schedule creation");
  const scheduleMutation = mutations.find((item) => item.path === "/api/schedule" && item.method === "POST");
  assert.equal(scheduleMutation?.body.jobId, "smoke-job");
  assert.equal(scheduleMutation?.body.clipId, "clip-one");
  assert.equal(scheduleMutation?.body.expectedClipVersion, 7);
  assert.deepEqual(scheduleMutation?.body.accountIds, ["smoke-youtube"]);
  assert.match(scheduleMutation?.body.scheduledFor, /Z$/);
  // The creation notice can appear while the approved delivery is still visible.
  await until(
    `document.querySelector('article time')?.dateTime === ${serializeForJsExpression(scheduleMutation.body.scheduledFor)}`,
    "new delivery in the schedule",
  );
  const rescheduleTime = new Date(Date.now() + 2 * 60 * 60 * 1000);
  const localScheduleTime = [
    rescheduleTime.getFullYear(),
    String(rescheduleTime.getMonth() + 1).padStart(2, "0"),
    String(rescheduleTime.getDate()).padStart(2, "0"),
  ].join("-") + `T${String(rescheduleTime.getHours()).padStart(2, "0")}:${String(rescheduleTime.getMinutes()).padStart(2, "0")}`;
  await clickButton("Reschedule", "article");
  await fill("#schedule-time", localScheduleTime);
  await clickButton("Save time", "[role=dialog]");
  await until("document.body.innerText.includes('Delivery rescheduled.')", "delivery rescheduling");
  const rescheduleMutation = mutations.find((item) => item.path === "/api/schedule/delivery-one" && item.method === "PATCH");
  assert.equal(rescheduleMutation?.body.scheduledFor, new Date(localScheduleTime).toISOString());
  await clickButton("Cancel", "article");
  await until("document.body.innerText.includes('Scheduled delivery cancelled.')", "schedule cancellation");
  assert(mutations.some((item) => item.method === "DELETE" && item.path === "/api/schedule/delivery-one"));
  console.log("PASS Scheduler creates, approves, reschedules, and cancels deliveries");

  fixtures["/api/live/streams"] = [{ id: "smoke-live", title: "Smoke Live Stream", creator_name: "Smoke Creator", platform: "youtube", source_url: "https://youtube.com/@smoke/live", hls_url: "", status: "live" }];
  await navigate("/app/live-console?streamId=smoke-live", "Live Channels");
  await until("document.querySelector('a[href=\"/app/inbox?clipId=smoke-clip\"]') !== null", "live clip inbox link");
  assert(requests.includes("/api/live/streams/smoke-live/status"), "Live Console did not use the streamId query parameter.");
  console.log("PASS live recording query and inbox destination");

  scheduleUnavailable = true;
  await navigate("/app/autopilot", "Scheduler");
  await until("document.body.innerText.includes('Could not load the schedule')", "schedule error notice");
  assert(!(await evaluate("document.body.innerText.includes('Nothing scheduled yet')")), "API failure was presented as an empty calendar.");
  console.log("PASS unavailable schedule API shows an error");
  scheduleUnavailable = false;

  delayChunk = "Studio-";
  await send("Page.navigate", { url: origin + "/app/studio" });
  await until("document.body.innerText.includes('Loading page…')", "lazy loading fallback");
  assert(await evaluate("Boolean(document.querySelector('.sidebar'))"), "Loading removed the app shell.");
  await until("document.body.innerText.includes('Editor & Styles')", "delayed editor chunk");
  delayChunk = "";
  await navigate("/app", "Dashboard");
  await pressKey("Tab", "Tab", 9);
  assert(await evaluate("document.activeElement?.classList.contains('skip-link')"), "Keyboard navigation should start at the skip link.");
  assert(await evaluate("document.activeElement.getBoundingClientRect().top >= 0"), "The focused skip link is offscreen.");
  await pressKey("Enter", "Enter", 13);
  await until("document.activeElement?.id === 'main-content'", "skip link moves focus to page content");
  console.log("PASS keyboard skip link focuses main content");
  await evaluate("document.querySelector('.sidebar').dataset.smoke = 'preserved'");
  const appCases = pageCases.filter(([, path]) => (path === "/app" || path.startsWith("/app/")) && path !== "/app/unknown" && path !== "/app/autopilot");
  const sidebarLinks = await evaluate("Array.from(document.querySelectorAll('.sidebar nav a'), el => el.getAttribute('href')).sort()");
  assert.deepEqual(sidebarLinks, appCases.map(([, path]) => path).sort(), "Every main app page should be discoverable in the sidebar when enabled.");
  for (const [, path, heading] of appCases) {
    exceptions.length = 0;
    const selector = 'a.nav-link[href="' + path + '"]';
    await evaluate("document.querySelector(" + JSON.stringify(selector) + ").click()");
    await waitForPage(path, heading);
    assert(await evaluate("document.querySelector('.sidebar')?.dataset.smoke === 'preserved'"), "Navigation remounted the app shell.");
  }
  console.log("PASS every sidebar page opens and preserves the app shell");

  failChunk = "Settings-";
  await send("Page.navigate", { url: origin + "/app/settings" });
  await until("document.body.innerText.includes('This page could not load')", "chunk error recovery");
  assert(await evaluate("Boolean(document.querySelector('.sidebar'))"), "Chunk failure removed navigation.");
  await screenshot("page-load-error");
  failChunk = "";
  await evaluate("document.querySelector('a[href=\"/app/inbox\"]').click()");
  await until("document.querySelector('h1')?.textContent === 'Inbox'", "navigation after chunk failure");
  console.log("PASS failed chunk keeps navigation and another page can open");
  await checkDiscoveryLayouts(false);
  await navigate("/app", "Dashboard");
  await screenshot("dashboard-desktop");
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await screenshot("dashboard-mobile");
  await evaluate("document.querySelector('.menu-btn').click()");
  await until("document.querySelector('.sidebar')?.classList.contains('open')", "mobile navigation opens");
  await evaluate("document.querySelector('a.nav-link[href=\"/app/studio\"]').click()");
  await waitForPage("/app/studio", "Editor & Styles");
  await evaluate("document.querySelector('#editor-tab-styles').click()");
  await until("!document.querySelector('#editor-panel-styles').hidden", "mobile saved styles tab");
  await until("!document.querySelector('.sidebar')?.classList.contains('open')", "mobile drawer closes after navigation");
  console.log("PASS retained page opens from the mobile drawer");
  await checkDiscoveryLayouts(true);
  console.log("All route smoke checks passed. API data was mocked; backend actions were not exercised.");
} finally {
  if (socket?.readyState === WebSocket.OPEN) {
    try { await send("Browser.close"); } catch { /* Browser may close the socket before replying. */ }
    socket.close();
  }
  for (const call of pending.values()) { clearTimeout(call.timer); call.reject(new Error("Browser closed")); }
  if (browser && browser.exitCode === null) {
    await Promise.race([new Promise((done) => browser.once("exit", done)), pause(2000)]);
    if (browser.exitCode === null) browser.kill();
  }
  await new Promise((done) => server.close(done));
  // Only remove the disposable profile created by this test.
  assert(profile.startsWith(join(tmpdir(), "clipgrid-ui-smoke-")));
  await rm(profile, { recursive: true, force: true, maxRetries: 3, retryDelay: 200 }).catch(() => {});
}
