// Live Code 확장. 화면은 PlayLab 편집기 자리의 탭에 띄우고, 옆 막대에는 주소 넣기와 공유 켜고 끄기만 둔다.
//  - PlayLab은 확장이 편집기 자리에 화면을 띄우는 길을 주지 않는다. 대신 html 파일의 "브라우저로 미리보기" 탭을 쓴다.
//    확장이 작은 html 파일(media/tab.html로 만든 것)을 열어 주고, 사용자가 지구본 단추를 누르면 그 탭에 화면이 뜬다.
//  - 그 탭은 이 PC의 127.0.0.1에 뜬 "다리"(아래 proxy)를 본다. 다리는 접속한 Live Code 서버의 웹 화면을 그대로 전하고,
//    맨 아래에 받기 막대(media/tab_bar.html)만 끼워 넣는다. 그래서 웹에 있는 기능이 모두 그대로 있다.
//  - 덧붙인 것: 보고 있는 파일을 내 실습 폴더에 받기(백업 뒤 덮어쓰기), 강사용이면 PlayLab 안에서 공유 켜고 끄기.
const vscode = require("vscode");
const http = require("node:http");
const https = require("node:https");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const crypto = require("node:crypto");
const { spawn, spawnSync } = require("node:child_process");
const updater = require("./update.js");

const MAX = 110_000_000;     // 받는 응답 하나의 최대 크기(서버의 엑셀 제한 100MB보다 조금 크게)
const BACKUP = ".live_code_backup";
const WIN = process.platform === "win32";
let quit = () => {};         // 확장이 내려갈 때 내가 띄운 서버를 끈다

function activate(context) {
  let view = null, base = context.globalState.get("server", ""), note = null, rev = 1;
  const media = (f) => fs.readFileSync(path.join(context.extensionPath, "media", f), "utf8");
  const post = (m) => view && view.webview.postMessage(m);
  // 강사용 설치 파일에만 공유 켜고 끄기가 있다(package.json의 liveCode.instructor, 묶을 때 정한다)
  // 강사용과 학생용은 따로 설치하는 다른 확장이다. 같이 깔려도 부딪치지 않게 화면 이름과 다리 번호가 다르다
  let instructor = false, viewId = "liveCode.view", pkg = {};
  try {
    pkg = JSON.parse(fs.readFileSync(path.join(context.extensionPath, "package.json"), "utf8"));
    instructor = !!(pkg.liveCode && pkg.liveCode.instructor);
    viewId = Object.values(pkg.contributes.views)[0][0].id;
  } catch (e) { /* 그대로 */ }
  if (process.env.LIVE_CODE_EXT_ROLE) instructor = process.env.LIVE_CODE_EXT_ROLE === "instructor";   // 시험·미리보기

  // ── 서버에 요청 ─────────────────────────────────────────────────────
  function call(route, { method = "GET", headers = {}, body = null, timeout = 8000 } = {}) {
    return new Promise((resolve, reject) => {
      let u;
      try { u = new URL(route, base); } catch (e) { return reject(new Error("주소가 올바르지 않습니다")); }
      const data = body == null ? null : Buffer.from(String(body));
      const req = (u.protocol === "https:" ? https : http).request(u, { method, timeout, headers: data ? { ...headers, "Content-Length": data.length } : headers }, (res) => {
        const chunks = []; let n = 0;
        res.on("data", (c) => { n += c.length; if (n > MAX) req.destroy(new Error("파일이 너무 큽니다")); else chunks.push(c); });
        res.on("end", () => resolve({ status: res.statusCode, body: Buffer.concat(chunks), type: String(res.headers["content-type"] || "") }));
      });
      req.on("timeout", () => req.destroy(new Error("서버가 응답하지 않습니다")));
      req.on("error", (e) => reject(new Error(e.code === "ECONNREFUSED" ? "그 주소에 Live Code가 떠 있지 않습니다" : e.code === "ENOTFOUND" ? "주소를 찾을 수 없습니다" : e.message)));
      req.end(data);
    });
  }
  async function get(route, timeout) {
    const r = await call(route, { timeout });
    if (r.status !== 200) throw new Error("서버 응답 " + r.status);
    return r.body;
  }
  const json = async (route) => JSON.parse((await get(route)).toString("utf8"));
  const q = encodeURIComponent;
  const fill = (s, cfg) => s.replace("__LC_CFG__", () => JSON.stringify(cfg).replace(/</g, "\\u003c"));

  // ── 다리: 편집기 탭이 보는 이 PC의 주소 ────────────────────────────────
  // 탭(미리보기)은 확장과 직접 말을 주고받지 못한다. 그래서 127.0.0.1에만 여는 작은 서버를 두고,
  //  · 그 밖의 모든 요청은 접속한 Live Code 서버로 그대로 넘기고(웹 화면, /api, /events, /lib)
  //  · /__lc/... 는 확장이 직접 답한다(받기, 주소 복사, 공유 중지). 화면에 심어 둔 열쇠(KEY)가 있어야 한다.
  // 열쇠는 다른 웹 페이지가 이 주소로 받기를 시키지 못하게 하려는 것이다(화면 글은 다른 출처에서 읽지 못한다).
  const KEY = crypto.randomBytes(16).toString("hex");
  let proxyPort = 0;
  const isMine = () => !!host && base === local();
  // 연결이 바뀌면 번호를 올린다. 열린 탭이 이 번호를 보고 스스로 다시 읽는다
  const bump = () => { rev++; };
  function reply(res, status, body, type = "application/json; charset=utf-8") {
    const data = Buffer.from(typeof body === "string" ? body : JSON.stringify(body));
    res.writeHead(status, { "Content-Type": type, "Content-Length": data.length, "Cache-Control": "no-store" });
    res.end(data);
  }
  const readBody = (req) => new Promise((resolve, reject) => {
    const chunks = []; let n = 0;
    req.on("data", (c) => { n += c.length; if (n > 1_000_000) reject(new Error("너무 큽니다")); else chunks.push(c); });
    req.on("end", () => { try { resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString("utf8")) : {}); } catch (e) { reject(new Error("잘못된 요청")); } });
    req.on("error", reject);
  });
  // 연결 전이거나 서버가 답하지 않을 때 탭에 보이는 화면. 연결되면 스스로 다시 읽는다
  const idle = (text) => fill(media("tab_idle.html"), { key: KEY, rev, text });
  // 서버의 웹 화면에 받기 막대를 끼운다. 내 공유면 강사용 주소로 들어온 것처럼 만든다(토큰은 파일에 적지 않는다)
  function dress(html) {
    if (!html.includes("<head>") || !html.includes("</body>")) throw new Error("Live Code 서버가 아닙니다");
    const mine = isMine();
    const cfg = { key: KEY, rev, base, host: new URL(base).host, mine, instructor, folder: !!folderPath() };
    const first = mine ? `<script>try{history.replaceState(null,"","#admin=${host.token}")}catch(e){}</script>` : "";
    return html.replace("<head>", () => "<head>" + first).replace("</body>", () => fill(media("tab_bar.html"), cfg) + "</body>");
  }
  async function bridge(req, res, u) {
    if (u.pathname === "/__lc/ping") {                       // 탭 파일이 다리가 떠 있는지 볼 때 쓴다. 내용이 없다
      res.writeHead(204, { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" }); return res.end();
    }
    if (req.headers["x-lc-key"] !== KEY) return reply(res, 403, { message: "열쇠가 없습니다" });
    const name = u.pathname.slice(6);
    try {
      if (name === "info") return reply(res, 200, { rev, on: !!base });
      if (name === "local") {
        const rel = u.searchParams.get("path") || "";
        return reply(res, 200, { local: await compare(rel) });
      }
      if (name.startsWith("host/")) return reply(res, 200, await barDo(name.slice(5), req));   // 막대 창과 단축키
      if (req.method !== "POST") return reply(res, 405, { message: "POST만 됩니다" });
      const m = await readBody(req);
      if (name === "save") {
        const r = await save(String(m.path || ""));
        if (m.show) {
          const uri = vscode.Uri.file(r.p);
          try { await vscode.window.showTextDocument(uri); } catch (e) { await vscode.commands.executeCommand("vscode.open", uri); }   // 엑셀·그림은 글로 열 수 없다
        }
        return reply(res, 200, { was: r.was, backup: r.backup || "" });
      }
      if (name === "saveAll") return reply(res, 200, await saveAll());
      if (name === "saveDir") return reply(res, 200, await saveAll(String(m.dir || "").replace(/^\/+|\/+$/g, "") || "/"));
      if (name === "copy") { await vscode.env.clipboard.writeText(String(m.text || "")); return reply(res, 200, {}); }
      if (name === "bye") { reply(res, 200, {}); return disconnect(); }
      if (name === "stop") {                                 // 공유 중지는 강사용에서, 내 공유를 보고 있을 때만
        if (!instructor || !isMine()) return reply(res, 403, { message: "내 공유가 아닙니다" });
        reply(res, 200, {}); return hostStop();
      }
      return reply(res, 404, { message: "없는 요청" });
    } catch (e) {
      if (!res.headersSent) reply(res, 400, { message: e && e.message ? e.message : String(e) });
    }
  }
  function relay(req, res, u) {
    const page = req.method === "GET" && u.pathname === "/";
    if (!base) return page ? reply(res, 200, idle(""), "text/html; charset=utf-8") : reply(res, 503, { message: "연결되지 않았습니다" });
    let to;
    try { to = new URL(u.pathname + u.search, base); } catch (e) { return reply(res, 502, { message: "주소가 올바르지 않습니다" }); }
    const headers = { ...req.headers, host: to.host, "accept-encoding": "identity" };
    delete headers.connection; delete headers["x-lc-key"]; delete headers.origin; delete headers.referer;
    const fail = (e) => {
      if (res.headersSent) return res.destroy();
      if (page) reply(res, 200, idle(`서버(${new URL(base).host})가 답하지 않습니다. 다시 붙는 중…`), "text/html; charset=utf-8");
      else reply(res, 502, { message: e.message });
    };
    const up = (to.protocol === "https:" ? https : http).request(to, { method: req.method, headers }, (r) => {
      if (page && r.statusCode === 200) {                    // 웹 화면만 받아서 막대를 끼운다
        const chunks = [];
        r.on("data", (c) => chunks.push(c));
        r.on("end", () => { try { reply(res, 200, dress(Buffer.concat(chunks).toString("utf8")), "text/html; charset=utf-8"); } catch (e) { reply(res, 200, idle(e.message), "text/html; charset=utf-8"); } });
        return r.on("error", fail);
      }
      res.writeHead(r.statusCode, r.headers);                // 나머지는 그대로 흘려보낸다(/events 같은 긴 응답도)
      r.pipe(res);
      r.on("error", () => res.destroy());
    });
    up.on("error", fail);
    res.on("close", () => up.destroy());
    req.pipe(up);
  }
  const proxy = http.createServer((req, res) => {
    // 이름을 속여 들어오는 요청(DNS 리바인딩)은 받지 않는다
    if (!/^(127\.0\.0\.1|localhost):\d+$/.test(String(req.headers.host || ""))) { res.writeHead(403); return res.end(); }
    let u;
    try { u = new URL(req.url, "http://127.0.0.1"); } catch (e) { res.writeHead(400); return res.end(); }
    if (u.pathname.startsWith("/__lc/")) bridge(req, res, u); else relay(req, res, u);
  });
  // 번호가 같아야 화면의 저장값(글자 크기, 이름, 읽은 메시지)이 남는다. 쓰는 중이면 다음 번호로 넘어간다
  const proxyUp = new Promise((resolve) => {
    const first = +process.env.LIVE_CODE_EXT_PORT || (instructor ? 8771 : 8791);
    let n = 0;
    const tryNext = () => proxy.listen(n < 9 ? first + n : 0, "127.0.0.1");
    proxy.on("error", (e) => { if (proxyPort || e.code !== "EADDRINUSE" || n >= 9) return; n++; tryNext(); });
    proxy.on("listening", () => { proxyPort = proxy.address().port; resolve(proxyPort); });
    tryNext();
  });

  // ── 편집기 탭 ───────────────────────────────────────────────────────
  // 탭으로 여는 html 파일. 실습 폴더를 건드리지 않게 확장의 저장 자리에 둔다. 다리의 주소만 들어 있다
  const tabDir = () => (context.globalStorageUri && context.globalStorageUri.fsPath) || path.join(os.tmpdir(), "live_code_playlab");
  const tabFile = () => path.join(tabDir(), "live_code.html");
  async function writeTab() {
    const html = media("tab.html").split("__PORT__").join(String(await proxyUp));
    fs.mkdirSync(tabDir(), { recursive: true });
    let old = null;
    try { old = fs.readFileSync(tabFile(), "utf8"); } catch (e) { /* 처음 */ }
    if (old !== html) fs.writeFileSync(tabFile(), html);      // 같으면 다시 쓰지 않는다(쓰면 열린 탭이 새로 고쳐진다)
  }
  // 파일을 편집기에 연다. 화면으로 바꾸는 단추(브라우저로 미리보기)는 사용자가 누른다
  async function openTab() {
    await writeTab();
    await vscode.window.showTextDocument(vscode.Uri.file(tabFile()));
  }
  // 옆 막대에 지금 상태를 알린다
  async function panel(n) {
    if (n !== undefined) note = n;
    if (!view) return;
    post({ t: "state", instructor, folder: folderPath(), last: context.globalState.get("lastServer", ""), base, mine: isMine(),
      host: base ? new URL(base).host : "", note, ver: pkg.version || "", upd: updText });
    note = null;
    await hostStatus();
  }
  async function disconnect() {
    base = ""; bump();
    await context.globalState.update("server", "");
    await panel(null);
  }

  // ── 내 실습 폴더에 받기 ──────────────────────────────────────────────
  function folderPath() {
    const f = vscode.workspace.workspaceFolders && vscode.workspace.workspaceFolders[0];
    return f ? f.uri.fsPath : "";
  }
  // 서버가 준 경로를 내 실습 폴더 안의 경로로. 폴더 밖으로 나가는 경로와 백업 폴더는 받지 않는다
  function target(rel) {
    const root = folderPath();
    if (!root) throw new Error("PlayLab에서 실습 폴더를 먼저 열어 주세요");
    rel = String(rel);
    const p = path.resolve(root, ...rel.split("/")), first = path.relative(root, p).split(path.sep)[0];
    if (path.isAbsolute(rel) || rel.includes("\\") || first === ".." || first === BACKUP || p === root) throw new Error("받을 수 없는 경로입니다");
    return { root, p };
  }
  const stamp = () => { const d = new Date(), z = (n) => String(n).padStart(2, "0"); return `${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}_${z(d.getHours())}${z(d.getMinutes())}${z(d.getSeconds())}`; };

  // 내 폴더의 파일이 강사 것과 같은지: same / diff / none(내 폴더에 없음) / nofolder
  async function compare(rel) {
    let t, old;
    try { t = target(rel); } catch (e) { return folderPath() ? "none" : "nofolder"; }
    try { old = fs.readFileSync(t.p); } catch (e) { return "none"; }
    return (await sameAs(rel, old)) ? "same" : "diff";
  }
  // 강사 것과 같은지는 sha256으로 본다. 탭이 몇 초마다 묻기 때문에 큰 파일을 매번 통째로 받으면 강의실 네트워크가 막힌다
  async function sameAs(rel, old) {
    const r = await call("/api/sum?path=" + q(rel), { timeout: 15000 });
    if (r.status === 200) return JSON.parse(r.body.toString("utf8")).sha256 === crypto.createHash("sha256").update(old).digest("hex");
    return old.equals(await get("/api/raw?path=" + q(rel), 15000));      // 1.11.0까지의 서버에는 /api/sum이 없다
  }
  // 내용이 다른 파일이 이미 있으면 .live_code_backup에 옮겨 두고 덮어쓴다
  async function save(rel, when) {
    if (isMine()) throw new Error("내가 공유하는 폴더입니다. 받을 필요가 없습니다");
    const { root, p } = target(rel);
    const old = fs.existsSync(p) ? fs.readFileSync(p) : null;
    if (old && (await sameAs(rel, old))) return { p, was: "same" };
    const data = await get("/api/raw?path=" + q(rel), 30000);
    let backup = null, was = "none";
    if (old) {
      was = "diff";
      backup = path.join(root, BACKUP, when || stamp(), ...rel.split("/"));
      fs.mkdirSync(path.dirname(backup), { recursive: true });
      fs.writeFileSync(backup, old);
    }
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, data);
    return { p, was, backup: backup && path.relative(root, backup).split(path.sep).join("/") };
  }

  // dir을 주면 그 폴더(하위 포함)만 받는다. 실습 폴더의 같은 경로에 쓴다
  async function saveAll(dir) {
    if (isMine()) throw new Error("내가 공유하는 폴더입니다. 받을 필요가 없습니다");
    const when = stamp(), n = { none: 0, diff: 0, same: 0, fail: 0 };
    const files = (await json("/api/state")).files.map((f) => f[0]).filter((f) => !dir || f.startsWith(dir + "/"));
    if (dir && !files.length) throw new Error("받을 파일이 없는 폴더입니다");
    for (const f of files) { try { n[(await save(f, when)).was]++; } catch (e) { n.fail++; } }
    return { n, total: files.length, backup: n.diff ? BACKUP + "/" + when : "" };
  }

  // ── 강사: 고른 폴더를 이 PC에서 공유한다 ───────────────────────────────
  // 서버(live_code.py)를 따로 띄우고, 끌 때는 내가 띄운 그 프로세스만 PID로 끈다.
  let host = context.globalState.get("host", null), child = null, starting = false;
  const local = () => "http://127.0.0.1:" + host.port;
  function serverFile() {
    return [path.join(context.extensionPath, "server", "live_code.py"), path.join(context.extensionPath, "..", "live_code.py")].find((f) => fs.existsSync(f));
  }
  // PlayLab을 Dock이나 시작 메뉴로 열면 PATH가 짧아서 uv를 못 찾는다. 흔한 설치 자리도 본다
  function runner() {
    const home = os.homedir(), exe = WIN ? ".exe" : "";
    const dirs = (process.env.PATH || "").split(path.delimiter).concat(
      [path.join(home, ".local", "bin"), path.join(home, ".cargo", "bin")], WIN ? [] : ["/opt/homebrew/bin", "/usr/local/bin"]);
    for (const d of dirs) { const f = d && path.join(d, "uv" + exe); if (f && fs.existsSync(f)) return [f, ["run", "--no-project"]]; }
    for (const name of WIN ? ["python", "py"] : ["python3", "python"]) {
      const r = spawnSync(name, ["-c", "import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)"], { timeout: 5000 });
      if (r.status === 0) return [name, []];
    }
    throw new Error("uv나 Python을 찾지 못했습니다. uv를 설치한 뒤 다시 눌러 주세요");
  }
  function hostGet(route, timeout = 2500) {
    return new Promise((resolve, reject) => {
      const req = http.get(local() + route, { timeout, headers: { "X-Admin": host.token } }, (res) => {
        let b = ""; res.setEncoding("utf8"); res.on("data", (c) => (b += c));
        res.on("end", () => { try { resolve(JSON.parse(b)); } catch (e) { reject(e); } });
      });
      req.on("timeout", () => req.destroy(new Error("timeout"))); req.on("error", reject);
    });
  }
  function hostPost(route, body) {
    return new Promise((resolve, reject) => {
      const data = Buffer.from(JSON.stringify(body || {}));
      const req = http.request(local() + route, { method: "POST", timeout: 4000, headers: { "X-Admin": host.token, "Content-Type": "application/json", "Content-Length": data.length } }, (res) => {
        let b = ""; res.setEncoding("utf8"); res.on("data", (c) => (b += c));
        res.on("end", () => { if (res.statusCode !== 200) return reject(new Error("서버 응답 " + res.statusCode)); try { resolve(JSON.parse(b)); } catch (e) { reject(e); } });
      });
      req.on("timeout", () => req.destroy(new Error("서버가 응답하지 않습니다"))); req.on("error", reject);
      req.end(data);
    });
  }
  // 내가 띄운 서버가 맞는지: 내가 만든 강사 토큰을 받아 주는지로 확인한다
  const mine = async () => { try { return !!host && (await hostGet("/api/admin")).ok === true; } catch (e) { return false; } };
  const forget = async () => { host = null; child = null; await context.globalState.update("host", null); };
  function kill(pid) {
    if (child && child.pid === pid && child.stdin) child.stdin.destroy();       // 먼저 관을 닫는다. PID로 못 끄는 손자 프로세스도 이것으로 끝난다
    try { if (WIN) spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], { timeout: 5000 }); else process.kill(pid); } catch (e) { /* 이미 끝남 */ }
  }
  // 공유할 폴더 후보: 연 폴더와 그 아래 두 단계까지. 강사 자료와 공유 폴더가 한 작업 폴더에 같이 있는 일이 많아서 고르게 한다
  const SKIP = new Set(["node_modules", "__pycache__", BACKUP]);
  function shareDirs() {
    const root = folderPath(), out = [];
    const walk = (rel, depth) => {
      let names = [];
      try { names = fs.readdirSync(path.join(root, rel), { withFileTypes: true }).filter((d) => d.isDirectory() && !d.name.startsWith(".") && !SKIP.has(d.name)).map((d) => d.name).sort(); } catch (e) { return; }
      for (const n of names) { if (out.length >= 200) return; const r = rel ? rel + "/" + n : n; out.push(r); if (depth < 2) walk(r, depth + 1); }
    };
    if (root) walk("", 1);
    return out;
  }
  const pickKey = () => "hostDir:" + folderPath();
  quit = () => { barStop(); if (child && child.pid) kill(child.pid); };
  // 공유가 내가 끄지 않았는데 끝났다(서버 오류 등). 보고 있던 화면을 정리한다
  async function lost() {
    const was = host && local();
    barStop();
    await forget();
    if (was && base === was) { base = ""; bump(); await context.globalState.update("server", ""); await panel({ text: "공유가 끝났습니다", kind: "err" }); }
  }
  async function hostStatus() {
    if (!instructor) return post({ t: "host", none: true });
    if (starting) return;
    if (host && !(await mine())) await lost();          // 꺼졌거나 다른 프로그램이 그 포트를 쓰고 있다
    if (!host) return post({ t: "host", on: false, folder: folderPath(), dirs: shareDirs(), pick: context.globalState.get(pickKey(), null), want: context.globalState.get("hostPort", 8000) });
    const [s, st, vw, ros] = await Promise.all([hostGet("/api/status"), hostGet("/api/state"), hostGet("/api/viewers").catch(() => ({ viewers: [] })), hostGet("/api/roster").catch(() => null)]);
    const poll = await pollNow(st.mseq).catch(() => null);
    if (!host) return;
    barStart();
    post({ t: "host", on: true, poll, roster: ros, folder: host.root, port: host.port, join: s.join, viewers: s.viewers, paused: s.paused, files: s.files, env: !!s.env,
      names: (vw.viewers || []).map((v) => String(v.name || v.ip || "이름 없음")).slice(0, 100), point: st.point || null,
      file: activeRel(), follow: !!context.globalState.get("follow", false), bar: !!bar, barOk: fs.existsSync(barFile()) });
  }

  // ── 강사: 막대 창 ────────────────────────────────────────────────────
  // PlayLab은 확장에 단축키도, 옆 막대 밖의 화면도 주지 않는다. 그래서 늘 위에 떠 있는 작은 창(host_bar.pyw)을
  // 따로 띄운다. 창과 단축키(host_bar.pyw --do …)는 다리의 /__lc/host/… 로 말을 걸고, 일은 여기서 한다.
  let bar = null, barShut = false, barNote = null;
  const barFile = () => path.join(context.extensionPath, "host_bar.pyw");
  function barStart() {
    if (bar || barShut || !host || !proxyPort || process.env.LIVE_CODE_EXT_BAR === "0" || !context.globalState.get("bar", true) || !fs.existsSync(barFile())) return;
    try {
      const [cmd, pre] = runner();
      const p = spawn(cmd, [...pre, barFile()], { windowsHide: true, stdio: "ignore",
        env: { ...process.env, LIVE_CODE_BAR_PORT: String(proxyPort), LIVE_CODE_BAR_KEY: KEY, PYTHONUTF8: "1" } });
      bar = p;
      p.on("error", () => { if (bar === p) { bar = null; barShut = true; } });
      p.on("exit", () => { if (bar === p) { bar = null; barShut = true; } });   // 강사가 창을 닫았다. 다시 켤 때까지 띄우지 않는다
    } catch (e) { barShut = true; }
  }
  function barStop() { const p = bar; bar = null; if (p && p.pid) kill(p.pid); }
  const say = (text, kind) => { barNote = { text: String(text), kind, at: Date.now() }; };
  // 웹 화면·옆 막대의 guessKind와 같은 규칙
  function guessKind(t) {
    t = String(t).trim();
    if (/^https?:\/\/\S+$/i.test(t)) return "link";
    if (/^#{1,6}\s|^```|^\s*[-*+]\s|^>\s|\[[^\]\n]+\]\([^)\n]+\)|^\|.*\|\s*$/m.test(t)) return "md";
    return /\n|[{}();=]|^\s{2,}\S/.test(t) ? "code" : "text";
  }
  async function barDo(op, req) {
    if (!instructor) throw new Error("강사용 확장에서만 됩니다");
    const on = !!host && (await mine());
    if (op === "poll") return { poll: on ? await lastPoll() : null };      // 가장 최근 투표·문제와 결과
    if (op === "roster" && req.method !== "POST") return on ? await hostGet("/api/roster") : { names: [], on: [] };
    if (op === "state") {
      if (!on) return { on: false };
      const [s, st] = await Promise.all([hostGet("/api/status"), hostGet("/api/state")]);
      return { on: true, paused: !!s.paused, viewers: s.viewers, point: st.point || null, file: activeRel(), follow: !!context.globalState.get("follow", false), note: barNote };
    }
    if (req.method !== "POST") throw new Error("POST만 됩니다");
    if (!on) throw new Error("공유 중이 아닙니다. PlayLab에서 공유를 먼저 시작해 주세요");
    const m = await readBody(req);
    let message;
    try {
      if (op === "point") message = await sendPoint(m);
      else if (op === "msg") message = await sendMsg({ ...m, kind: m.kind || guessKind(m.text || "") });
      else if (op === "pause") {
        const to = m.toggle ? !(await hostGet("/api/status")).paused : !!m.on;
        await hostPost("/api/pause", { on: to });
        message = to ? "일시정지했습니다" : "다시 보내는 중입니다";
      } else if (op === "follow") {
        await context.globalState.update("follow", !!m.on);
        message = m.on ? "파일 따라가기를 켰습니다" : "파일 따라가기를 껐습니다";
      } else if (op === "pollend") message = await endPoll(m.id);
      else if (op === "roster") message = await editRoster(m);
      else throw new Error("없는 요청");
    } catch (e) { say(e && e.message ? e.message : String(e), "err"); throw e; }
    say(message, "ok");
    hostStatus().catch(() => {});
    return { message };
  }

  // ── 강사: 편집기에서 바로 쓰는 강사 기능 ──────────────────────────────
  // PlayLab은 확장에 커서 자리와 고른 글을 알려 주지 않는다(열린 파일의 경로만 안다).
  // 그래서 "여기 보세요"는 강사가 복사한 글(클립보드)이 그 파일의 어디에 있는지 찾아서 보낸다. 줄·셀 번호를 직접 적어도 된다.
  function activePath() {
    const e = vscode.window.activeTextEditor, f = e && e.document && (e.document.fileName || (e.document.uri && e.document.uri.fsPath));
    return f && f !== tabFile() ? f : "";
  }
  // 편집기에 열린 파일의 공유 폴더 안 경로. 공유 폴더 밖이면 ""
  function activeRel() {
    const f = activePath();
    if (!f || !host) return "";
    const rel = path.relative(host.root, f);
    return !rel || rel.split(path.sep)[0] === ".." || path.isAbsolute(rel) ? "" : rel.split(path.sep).join("/");
  }
  const norm = (t) => String(t).replace(/\r\n?/g, "\n");
  // 복사한 글이 파일의 몇째 줄(노트북은 몇째 셀)에 있는지. 학생이 보는 것은 저장된 파일이므로 디스크의 것을 본다
  function locate(file, clip) {
    const want = norm(clip).replace(/^\n+|\s+$/g, "");
    if (!want.trim()) return 0;
    const text = norm(fs.readFileSync(file, "utf8")), firstLine = want.split("\n").find((l) => l.trim()) || "";
    if (/\.ipynb$/i.test(file)) {
      let cells = [];
      try { cells = (JSON.parse(text).cells || []).map((c) => norm(Array.isArray(c.source) ? c.source.join("") : c.source || "")); } catch (e) { return 0; }
      let i = cells.findIndex((c) => c.includes(want));
      if (i < 0) i = cells.findIndex((c) => c.split("\n").some((l) => l.trim() === firstLine.trim()));
      return i + 1;
    }
    let at = text.indexOf(want);
    if (at < 0) { const i = text.split("\n").findIndex((l) => l.trim() === firstLine.trim()); return i + 1; }
    at += want.length - want.trimStart().length;
    return text.slice(0, at).split("\n").length;
  }
  async function sendPoint(m) {
    if (m.clear) { await hostPost("/api/point", {}); return "여기 보세요를 지웠습니다"; }
    const file = activePath(), rel = activeRel();
    if (!file) throw new Error("편집기에서 파일을 먼저 여세요");
    if (!rel) throw new Error("공유 폴더 밖의 파일입니다: " + path.basename(file));
    const nb = /\.ipynb$/i.test(file), unit = nb ? "번째 셀" : "줄";
    let n = Math.floor(+m.n) || 0;
    if (!n) {
      const clip = await vscode.env.clipboard.readText();
      if (!String(clip || "").trim()) throw new Error("보여 줄 부분을 고르고 복사(⌘C / Ctrl+C)한 뒤 눌러 주세요");
      n = locate(file, clip);
      if (!n) throw new Error("복사한 글을 저장된 " + path.basename(file) + "에서 찾지 못했습니다. 저장했는지 확인해 주세요");
    }
    const r = await hostPost("/api/point", { path: rel, n });
    if (!r.point) throw new Error("학생에게 공유되지 않는 파일입니다: " + rel);
    return `여기 보세요: ${rel} ${n}${unit}`;
  }
  const ASKS = ["poll", "quiz", "short"];                 // 답을 받는 메시지: 투표, 객관식, 주관식
  async function sendMsg(m) {
    const r = await hostPost("/api/msg", { kind: String(m.kind || "text"), text: String(m.text || ""), lang: String(m.lang || ""),
      ...(ASKS.includes(m.kind) ? { opts: m.opts, multi: !!m.multi, secs: m.secs || 0 } : {}) });
    if (!r.ok) throw new Error(r.msg || "보내지 못했습니다");
    return m.kind === "poll" ? "투표를 보냈습니다" : ASKS.includes(m.kind) ? "문제를 냈습니다" : "팝업 메시지를 보냈습니다";
  }
  // 학생 명단에서 한 사람씩: { add: 이름들 } | { rename: [전, 뒤] } | { del: 이름 }. 명단을 통째로 바꾸는 names는 넘기지 않는다
  async function editRoster(m) {
    const b = m.add !== undefined ? { add: String(m.add) } : m.del !== undefined ? { del: String(m.del) } : { rename: m.rename };
    const r = await hostPost("/api/roster", b);
    if (!r.ok) throw new Error(r.msg || "명단을 고치지 못했습니다");
    return r.msg;
  }
  async function lastPoll() { return ((await hostGet("/api/msgs")).msgs || []).filter((x) => ASKS.includes(x.kind)).pop() || null; }
  async function endPoll(id) { await hostPost("/api/msg", { end: id }); return "끝냈습니다"; }
  // 옆 막대는 3초마다 묻는다. 진행 중인 투표가 없고 새 메시지도 없으면 메시지 전체를 다시 받지 않는다
  let pollSeen = { key: "", poll: null };
  async function pollNow(mseq) {
    const key = host.token + ":" + mseq;
    if (pollSeen.key !== key || (pollSeen.poll && pollSeen.poll.open)) pollSeen = { key, poll: await lastPoll() };
    return pollSeen.poll;
  }
  // 편집기에서 다른 파일로 옮기면 학생에게 그 파일을 알린다(켜 두었을 때만)
  let followT = null;
  if (vscode.window.onDidChangeActiveTextEditor) context.subscriptions.push(vscode.window.onDidChangeActiveTextEditor(() => {
    if (!instructor || !host) return;
    clearTimeout(followT);
    followT = setTimeout(async () => {
      try {
        const rel = activeRel();
        if (rel && context.globalState.get("follow", false) && (await mine())) await hostPost("/api/point", { path: rel, n: 1 });
        await hostStatus();
      } catch (e) { /* 다음에 다시 */ }
    }, 400);
  }));
  async function hostStart(want, dir) {
    if (starting) return;
    if (host && (await mine())) return hostOpen();
    const top = folderPath();
    if (!top) throw new Error("PlayLab에서 공유할 폴더를 먼저 열어 주세요");
    if (typeof dir !== "string") throw new Error("공유할 폴더를 골라 주세요");
    const root = path.resolve(top, ...dir.split("/").filter(Boolean)), out = path.relative(top, root);
    if (out.split(path.sep)[0] === ".." || path.isAbsolute(out) || dir.includes("\\")) throw new Error("연 폴더 안의 폴더만 공유할 수 있습니다");
    if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) throw new Error("폴더가 없습니다: " + dir);
    await context.globalState.update(pickKey(), dir);
    await context.globalState.update("hostPort", +want || 8000);
    const file = serverFile();
    if (!file) throw new Error("확장 안에 서버 파일(live_code.py)이 없습니다");
    const [cmd, pre] = runner(), first = +want || 8000, token = crypto.randomBytes(12).toString("hex");
    starting = true;
    try {
      let why = "";
      for (let port = first; port < first + 10; port++) {
        post({ t: "hostWait", port });
        const args = [...pre, file, root, "--port", String(port)];
        if (process.env.LIVE_CODE_EXT_DATA) args.push("--data-dir", process.env.LIVE_CODE_EXT_DATA);   // 시험할 때만
        // 표준 입력에 관을 꽂아 둔다. PlayLab이 어떻게 끝나든 관이 닫히면 서버가 스스로 끝난다(live_code.py의 with_parent).
        // Windows에서는 uv를 PID로 꺼도 그 아래 python이 남아 포트를 쥐고 있었다
        const p = spawn(cmd, args, { cwd: root, windowsHide: true, stdio: ["pipe", "ignore", "pipe"],
          env: { ...process.env, LIVE_CODE_ADMIN: token, LIVE_CODE_WITH_PARENT: "1", PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" } });
        let err = "", gone = false;
        p.stderr.setEncoding("utf8"); p.stderr.on("data", (c) => { err = (err + c).slice(-2000); });
        p.stdin.on("error", () => {});
        p.on("error", (e) => { gone = true; err += e.message; });
        p.on("exit", () => { gone = true; p.stdin.destroy();   // uv만 끝나고 python이 남았으면 관을 닫아 같이 끝낸다
          if (child === p) { child = null; lost().catch(() => {}); } });
        host = { pid: p.pid, port, token, root };
        let up = false;
        for (let i = 0; i < 150 && !gone && !up; i++) { await new Promise((r) => setTimeout(r, 200)); up = await mine(); }   // uv가 Python을 처음 받는 PC는 오래 걸린다
        if (up) {
          child = p; starting = false;
          await context.globalState.update("host", host);
          barShut = false;
          return hostOpen(false);                           // 탭은 열지 않는다. 강사 기능은 옆 막대에 있고, 탭은 "강사 화면 탭"을 누를 때 연다
        }
        if (!gone) kill(p.pid);
        host = null;
        why = (err.trim().split("\n").pop() || "서버가 뜨지 않았습니다").trim();
        if (!/포트/.test(why)) break;                      // 포트가 쓰는 중일 때만 다음 번호로 넘어간다
      }
      throw new Error(why);
    } finally { starting = false; }
  }
  async function hostStop() {
    const was = host && local(), p = child;
    barStop();
    child = null;                                           // 내가 끄는 것이므로 "공유가 끝났습니다"로 알리지 않는다
    if (host && (await mine())) kill(host.pid); else if (p && p.pid) kill(p.pid);
    await forget();
    if (was && base === was) { base = ""; await context.globalState.update("server", ""); }
    bump();
    await panel({ text: "공유를 멈췄습니다", kind: "ok" });
    if (updWait) update().catch(() => {});                  // 공유 중이라 미뤄 둔 업데이트
  }
  // 내 공유를 강사 화면으로 본다
  async function hostOpen(tab = true) {
    if (base !== local()) { base = local(); bump(); }
    await context.globalState.update("server", base);
    if (tab) await openTab();
    await panel(null);
  }

  // ── 옆 막대에서 온 말 ────────────────────────────────────────────────
  // 옆 막대는 확장이 가진 화면(media/panel.html)뿐이다. 서버가 준 화면은 여기로 말을 보내지 못한다
  async function onMessage(m) {
    try {
      if (m.t === "ready") { await panel();
      } else if (m.t === "update") { await update(true);
      } else if (m.t === "connect") { if (instructor) throw new Error("강사용에서는 내 공유만 봅니다. 다른 공유는 학생용 확장으로 보세요"); await connect(m.url);
      } else if (m.t === "disconnect") { await disconnect();
      } else if (m.t === "openTab") { if (base) await openTab();
      } else if (m.t === "browser") {                       // 편집기 탭 대신 바깥 브라우저로 본다
        if (isMine()) await vscode.env.openExternal(vscode.Uri.parse(`http://localhost:${host.port}/#admin=${host.token}`));
        else if (base) await vscode.env.openExternal(vscode.Uri.parse(base + "/"));
      } else if (m.t === "copy") { await vscode.env.clipboard.writeText(String(m.text));
      } else if (/^host/.test(m.t)) {
        if (!instructor) { if (m.t === "host") post({ t: "host", none: true }); return; }   // 공유 켜고 끄기는 강사용에서만
        if (m.t === "host") await hostStatus();
        else if (m.t === "hostStart") await hostStart(m.port, m.dir);
        else if (m.t === "hostStop") await hostStop();
        else if (m.t === "hostResume" && host && (await mine())) await hostOpen();
        else if (host && (await mine())) {                    // 아래는 공유 중일 때만
          let done = "";
          if (m.t === "hostPause") await hostPost("/api/pause", { on: !!m.on });
          else if (m.t === "hostEnv") {                       // .env 파일도 보일지. 서버를 다시 띄우면 꺼진다
            const r = await hostPost("/api/env", { on: !!m.on });
            done = r.env ? ".env 파일을 학생에게 보입니다" : ".env 파일을 숨겼습니다";
          }
          else if (m.t === "hostPoint") done = await sendPoint(m);
          else if (m.t === "hostMsg") done = await sendMsg(m);
          else if (m.t === "hostRoster") done = await editRoster(m);
          else if (m.t === "hostPollEnd") done = await endPoll(m.id);
          else if (m.t === "hostFollow") await context.globalState.update("follow", !!m.on);
          else if (m.t === "hostBar") {                       // 막대 창 켜고 끄기
            await context.globalState.update("bar", !!m.on);
            barShut = false;
            if (m.on) barStart(); else barStop();
          }
          else if (m.t === "hostFile") {                      // 열린 파일 내용을 팝업 칸에 넣는다
            const f = activePath();
            if (!f) throw new Error("편집기에서 파일을 먼저 여세요");
            if (fs.statSync(f).size > 100_000) throw new Error("파일이 너무 큽니다");
            post({ t: "hostFile", text: fs.readFileSync(f, "utf8"), name: path.basename(f) });
          }
          if (done) post({ t: "done", for: m.t, message: done });
          await hostStatus();
        }
      }
    } catch (e) {
      post({ t: "error", for: m.t, message: e && e.message ? e.message : String(e) });
    }
  }
  async function connect(url) {
    let u = String(url || "").trim();
    if (u && !/^https?:\/\//i.test(u)) u = "http://" + u;
    const old = base;
    base = u.replace(/#.*$/, "").replace(/\/+$/, "");
    try { await json("/api/state"); } catch (e) { base = old; throw e; }   // 안 되면 주소를 바꾸지 않는다
    bump();
    await context.globalState.update("server", base);
    await context.globalState.update("lastServer", base);
    await openTab();
    await panel(null);
  }

  // ── 스스로 업데이트 ──────────────────────────────────────────────────
  // PlayLab에는 확장 업데이트가 없다. GitHub에 새 버전이 있으면 받아서 설치된 자리의 파일을 바꾸고(update.js),
  // "workbench.action.reloadWindow"로 이 확장만 다시 띄운다(PlayLab은 이 명령을 "그 확장만 다시 시작"으로 처리한다).
  // 강사용은 다시 뜨면 공유가 꺼지므로 공유 중에는 미뤄 두었다가 공유를 멈추면 한다.
  let updText = "", updBusy = false, updWait = false, updTimer = null;
  const updDev = fs.existsSync(path.join(context.extensionPath, "build_vsix.py"));   // 저장소에서 바로 돌리는 중이면 건드리지 않는다
  async function update(asked = false) {
    const tell = (text) => { updText = text; post({ t: "upd", text }); };
    if (!updater.enabled() || updDev || !pkg.name) { if (asked) tell("이 실행에서는 업데이트를 확인하지 않습니다"); return "off"; }
    if (updBusy) return "busy";
    updBusy = true;
    try {
      if (asked) tell("확인하는 중…");
      const r = await updater.look(pkg);
      if (!r.newer) { updWait = false; if (asked) tell("최신 버전입니다"); else updText = ""; return "same"; }
      if (host || starting) { updWait = true; tell(`새 버전 ${r.latest}이 있습니다. 공유를 멈추면 업데이트합니다`); return "wait"; }
      tell(`새 버전 ${r.latest}을 받는 중…`);
      await updater.install(context.extensionPath, pkg, r.latest);
      updWait = false;
      await context.globalState.update("updated", { from: pkg.version, to: r.latest });
      tell(`${r.latest}로 바꿨습니다. 확장을 다시 띄웁니다…`);
      try { await vscode.commands.executeCommand("workbench.action.reloadWindow"); }
      catch (e) { tell(`${r.latest}로 바꿨습니다. 확장 탭의 "확장 다시 시작"을 누르면 적용됩니다`); }
      return "updated";
    } catch (e) {
      tell(asked ? "업데이트하지 못했습니다: " + (e && e.message ? e.message : e) : "");   // 스스로 확인하다 안 된 것은 조용히 넘어간다
      return "error";
    } finally { updBusy = false; }
  }
  const updDone = context.globalState.get("updated", null);
  if (updDone) {                                             // 방금 업데이트로 다시 뜬 것이면 한 번 알린다
    context.globalState.update("updated", null);
    if (updDone.to === pkg.version) note = { text: `Live Code를 ${updDone.to}로 업데이트했습니다`, kind: "ok" };
  }
  if (updater.enabled() && !updDev) {
    const first = setTimeout(() => update().catch(() => {}), 4000);
    updTimer = setInterval(() => update().catch(() => {}), 6 * 3600 * 1000);
    first.unref(); updTimer.unref();
    context.subscriptions.push({ dispose: () => { clearTimeout(first); clearInterval(updTimer); } });
  }

  context.subscriptions.push(vscode.window.registerWebviewViewProvider(viewId, {
    resolveWebviewView(v) {
      view = v;
      v.webview.options = { enableScripts: true };
      v.webview.onDidReceiveMessage(onMessage);
      v.webview.html = media("panel.html");
    },
  }), { dispose: () => proxy.close() }, { dispose: () => quit() });
  writeTab().catch(() => {});                                // 다리 번호가 바뀌었으면 열려 있던 탭이 따라오게
  process.once("exit", () => quit());
  return { ready: proxyUp, key: KEY, tabFile, update };      // 시험에서 쓴다
}

module.exports = { activate, deactivate() { quit(); } };
