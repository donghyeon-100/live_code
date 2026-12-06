// Live Code 확장. PlayLab의 옆 막대에 Live Code 웹 화면을 그대로 띄운다.
//  - 웹 화면은 서버가 주는 것(GET /)을 받아서 쓴다. 그래서 웹에 있는 기능이 모두 그대로 있고, 서버가 바뀌면 같이 바뀐다.
//  - PlayLab의 웹뷰는 바깥 주소로 나가지 못한다(CSP). 화면의 fetch·EventSource·그림·라이브러리 요청을
//    media/page_shim.js가 가로채 여기(Node)로 넘기고, 여기서 서버에 대신 묻는다.
//  - 덧붙인 것: 보고 있는 파일을 내 실습 폴더에 받기(백업 뒤 덮어쓰기), 강사용이면 PlayLab 안에서 공유 켜고 끄기.
const vscode = require("vscode");
const http = require("node:http");
const https = require("node:https");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const crypto = require("node:crypto");
const { spawn, spawnSync } = require("node:child_process");

const MAX = 20_000_000;      // 받는 응답 하나의 최대 크기
const BACKUP = ".live_code_backup";
const WIN = process.platform === "win32";
let quit = () => {};         // 확장이 내려갈 때 내가 띄운 서버를 끈다

function activate(context) {
  let view = null, base = context.globalState.get("server", ""), mode = "shell", shellNote = null;
  const streams = new Map();
  const media = (f) => fs.readFileSync(path.join(context.extensionPath, "media", f), "utf8");
  const post = (m) => view && view.webview.postMessage(m);
  // 강사용 설치 파일에만 공유 켜고 끄기가 있다(package.json의 liveCode.instructor, 묶을 때 정한다)
  let instructor = process.env.LIVE_CODE_EXT_ROLE === "instructor";
  try { instructor = instructor || !!JSON.parse(fs.readFileSync(path.join(context.extensionPath, "package.json"), "utf8")).liveCode.instructor; } catch (e) { /* 학생용 */ }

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
  const ours = (u) => typeof u === "string" && u.startsWith("/") && !u.startsWith("//");

  // 화면이 보낸 요청을 서버에 대신 보낸다. 서버 안의 경로만, 정해 둔 머리말만 넘긴다
  async function relay(m) {
    if (!ours(m.url)) return { status: 0 };
    const headers = {};
    for (const k of ["X-Admin", "Content-Type"]) {
      const v = m.headers && (m.headers[k] ?? m.headers[k.toLowerCase()]);
      if (typeof v === "string") headers[k] = v;
    }
    const method = ["GET", "POST"].includes(m.method) ? m.method : "GET";
    const r = await call(m.url, { method, headers, body: method === "POST" ? m.body : null, timeout: 20000 });
    let body = r.body;
    if (r.status === 200 && /^text\/css/.test(r.type)) body = Buffer.from(await fonts(body.toString("utf8"), m.url));
    return { status: r.status, type: r.type, b64: body.toString("base64") };
  }
  // 글꼴은 웹뷰가 바깥에서 받지 못한다. CSS 안의 woff2를 data 주소로 바꿔 넣는다(수식 KaTeX)
  async function fonts(css, route) {
    const dir = route.replace(/[^/]*$/, ""), names = [...new Set([...css.matchAll(/url\(([\w./-]+\.woff2)\)/g)].map((x) => x[1]))];
    const got = await Promise.all(names.map((n) => call(dir + n, { timeout: 15000 }).then((r) => (r.status === 200 ? r.body.toString("base64") : null), () => null)));
    names.forEach((n, i) => { if (got[i]) css = css.split(`url(${n})`).join(`url(data:font/woff2;base64,${got[i]})`); });
    return css;
  }

  // 실시간 알림(SSE). 끊기면 3초 뒤 다시 붙는다(브라우저의 EventSource가 하던 일)
  function sseOpen(id, url) {
    if (!ours(url)) return;
    const s = { req: null, timer: null };
    streams.set(id, s);
    const fail = () => { if (streams.get(id) !== s) return; post({ t: "sseErr", id }); clearTimeout(s.timer); s.timer = setTimeout(run, 3000); };
    const run = () => {
      if (streams.get(id) !== s) return;
      let u;
      try { u = new URL(url, base); } catch (e) { return; }
      const req = (u.protocol === "https:" ? https : http).get(u, (res) => {
        if (res.statusCode !== 200) { res.resume(); return fail(); }
        post({ t: "sseOpen", id });
        let buf = "";
        res.setEncoding("utf8");
        res.on("data", (c) => {
          buf += c;
          let i;
          while ((i = buf.indexOf("\n\n")) >= 0) {
            const data = buf.slice(0, i).split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).replace(/^ /, "")).join("\n");
            buf = buf.slice(i + 2);
            if (data && streams.get(id) === s) post({ t: "sseMsg", id, data });
          }
        });
        res.on("end", fail);
      });
      req.on("error", fail);
      s.req = req;
    };
    run();
  }
  function sseClose(id) {
    const s = streams.get(id);
    if (!s) return;
    streams.delete(id); clearTimeout(s.timer);
    if (s.req) { s.req.removeAllListeners("error"); s.req.on("error", () => {}); s.req.destroy(); }
  }
  const stop = () => { for (const id of [...streams.keys()]) sseClose(id); };

  // ── 화면 만들기 ─────────────────────────────────────────────────────
  const inline = (s) => s.replace(/<\/(script|style)/gi, "<\\/$1");
  // 서버의 웹 화면을 웹뷰에서 돌 수 있게 손본다
  async function pageHtml() {
    let html = (await get("/")).toString("utf8");
    // 1) 주소(location)는 웹뷰의 것이 아니라 서버의 것으로 보이게 한다(QR 주소, 강사용 주소, 새로고침)
    html = html.replace(/(?<![\w.$])location\./g, "__lcLoc.");
    // 2) 처음부터 들어 있는 라이브러리는 받아서 안에 넣는다. 나중에 부르는 것은 page_shim.js가 맡는다
    const tags = [...html.matchAll(/<link\b[^>]*?href="(\/lib\/[^"]+)"[^>]*>|<script\b[^>]*?src="(\/lib\/[^"]+)"[^>]*><\/script>/g)];
    const got = await Promise.all(tags.map((t) => relay({ url: t[1] || t[2] }).then((r) => (r.status === 200 ? Buffer.from(r.b64, "base64").toString("utf8") : ""), () => "")));
    tags.forEach((t, i) => {
      const id = (/\bid="([^"]+)"/.exec(t[0]) || [])[1], idAttr = id ? ` id="${id}"` : "";
      const off = t[1] && /\sdisabled\b/.test(t[0]) ? "<script>document.currentScript.previousElementSibling.disabled=true</script>" : "";
      html = html.replace(t[0], () => (t[1] ? `<style${idAttr}>${inline(got[i])}</style>${off}` : `<script${idAttr}>${inline(got[i])}</script>`));
    });
    // 3) 통신을 가로채는 코드는 맨 앞에, 받기·끊기 막대는 맨 뒤에 넣는다
    const mine = !!host && base === local();
    const cfg = { base, mine, admin: mine ? host.token : "", folder: !!folderPath(), store: context.globalState.get("store", {}) };
    const u = new URL(base);
    Object.assign(cfg, { hostname: u.hostname, host: u.host, protocol: u.protocol });
    const shim = `<script>${inline(media("page_shim.js").replace("__LC_CFG__", () => JSON.stringify(cfg).replace(/</g, "\\u003c")))}</script>`;
    if (!html.includes("<head>") || !html.includes("</body>")) throw new Error("Live Code 서버가 아닙니다");
    return html.replace("<head>", () => "<head>" + shim).replace("</body>", () => media("page_bar.html") + "</body>");
  }
  // 연결돼 있으면 웹 화면, 아니면 주소를 넣는 화면
  async function show(note) {
    if (!view) return;
    stop();
    if (note !== undefined) shellNote = note;
    if (base) {
      try { const html = await pageHtml(); mode = "page"; view.webview.html = html; return; }
      catch (e) { shellNote = { text: e && e.message ? e.message : String(e), kind: "err" }; }
    }
    mode = "shell";
    view.webview.html = media("shell.html") + "<!-- " + Date.now() + " -->";   // 같은 글이면 다시 그리지 않으므로 매번 다르게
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
  function compare(rel, data) {
    let t;
    try { t = target(rel); } catch (e) { return folderPath() ? "none" : "nofolder"; }
    try { return fs.readFileSync(t.p).equals(data) ? "same" : "diff"; } catch (e) { return "none"; }
  }
  // 내용이 다른 파일이 이미 있으면 .live_code_backup에 옮겨 두고 덮어쓴다
  async function save(rel, when) {
    if (host && base === local()) throw new Error("내가 공유하는 폴더입니다. 받을 필요가 없습니다");
    const { root, p } = target(rel);
    const data = await get("/api/raw?path=" + q(rel), 15000);
    let backup = null, was = "none";
    if (fs.existsSync(p)) {
      const old = fs.readFileSync(p);
      if (old.equals(data)) return { p, was: "same" };
      was = "diff";
      backup = path.join(root, BACKUP, when || stamp(), ...rel.split("/"));
      fs.mkdirSync(path.dirname(backup), { recursive: true });
      fs.writeFileSync(backup, old);
    }
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, data);
    return { p, was, backup: backup && path.relative(root, backup).split(path.sep).join("/") };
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
  // 내가 띄운 서버가 맞는지: 내가 만든 강사 토큰을 받아 주는지로 확인한다
  const mine = async () => { try { return !!host && (await hostGet("/api/admin")).ok === true; } catch (e) { return false; } };
  const forget = async () => { host = null; child = null; await context.globalState.update("host", null); };
  function kill(pid) {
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
  quit = () => { if (child && child.pid) kill(child.pid); };
  // 공유가 내가 끄지 않았는데 끝났다(서버 오류 등). 보고 있던 화면을 정리한다
  async function lost() {
    const was = host && local();
    await forget();
    if (was && base === was) { base = ""; await context.globalState.update("server", ""); await show({ text: "공유가 끝났습니다", kind: "err" }); }
  }
  async function hostStatus() {
    if (!instructor) return post({ t: "host", none: true });
    if (starting) return;
    if (host && !(await mine())) await lost();          // 꺼졌거나 다른 프로그램이 그 포트를 쓰고 있다
    if (!host) return post({ t: "host", on: false, folder: folderPath(), dirs: shareDirs(), pick: context.globalState.get(pickKey(), null), want: context.globalState.get("hostPort", 8000) });
    const s = await hostGet("/api/status");
    post({ t: "host", on: true, folder: host.root, port: host.port, join: s.join, viewers: s.viewers, paused: s.paused, files: s.files });
  }
  async function hostStart(want, dir) {
    if (starting) return;
    if (host && (await mine())) { base = local(); return show(null); }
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
        const p = spawn(cmd, args, { cwd: root, windowsHide: true, stdio: ["ignore", "ignore", "pipe"],
          env: { ...process.env, LIVE_CODE_ADMIN: token, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8", PYTHONUNBUFFERED: "1" } });
        let err = "", gone = false;
        p.stderr.setEncoding("utf8"); p.stderr.on("data", (c) => { err = (err + c).slice(-2000); });
        p.on("error", (e) => { gone = true; err += e.message; });
        p.on("exit", () => { gone = true; if (child === p) { child = null; lost().catch(() => {}); } });
        host = { pid: p.pid, port, token, root };
        let up = false;
        for (let i = 0; i < 150 && !gone && !up; i++) { await new Promise((r) => setTimeout(r, 200)); up = await mine(); }   // uv가 Python을 처음 받는 PC는 오래 걸린다
        if (up) {
          child = p; starting = false;
          await context.globalState.update("host", host);
          base = local(); await context.globalState.update("server", base);
          return show(null);                                // 내 공유를 강사 화면으로 연다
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
    child = null;                                           // 내가 끄는 것이므로 "공유가 끝났습니다"로 알리지 않는다
    if (host && (await mine())) kill(host.pid); else if (p && p.pid) kill(p.pid);
    await forget();
    if (was && base === was) { base = ""; await context.globalState.update("server", ""); }
    await show({ text: "공유를 멈췄습니다", kind: "ok" });
  }

  // ── 화면에서 온 말 ───────────────────────────────────────────────────
  let storeT = null;
  async function onMessage(m) {
    try {
      if (m.t === "req") {
        let r;
        try { r = await relay(m); } catch (e) { r = { status: 0 }; }
        post({ t: "res", id: m.id, ...r });
      } else if (m.t === "sse") { sseOpen(m.id, m.url);
      } else if (m.t === "sseClose") { sseClose(m.id);
      } else if (m.t === "store") {                         // 화면의 localStorage 대신(글자 크기, 이름, 읽은 메시지 등)
        const s = { ...context.globalState.get("store", {}) };
        if (typeof m.k === "string" && m.k.length < 100) { if (m.v == null) delete s[m.k]; else s[m.k] = String(m.v).slice(0, 20000); }
        await context.globalState.update("store", s);
      } else if (m.t === "ready") {                         // 주소 넣는 화면이 떴다
        post({ t: "hello", server: context.globalState.get("lastServer", ""), folder: folderPath(), instructor, note: shellNote });
        shellNote = null;
        await hostStatus();
      } else if (m.t === "connect") { await connect(m.url);
      } else if (m.t === "disconnect") { base = ""; await context.globalState.update("server", ""); await show(null);
      } else if (m.t === "reload") { await show(null);
      } else if (m.t === "local") {
        const data = await get("/api/raw?path=" + q(m.path), 15000);
        post({ t: "local", path: m.path, local: compare(m.path, data) });
      } else if (m.t === "save") {
        const r = await save(m.path);
        post({ t: "saved", path: m.path, was: r.was, backup: r.backup || "" });
        if (m.show) await vscode.window.showTextDocument(vscode.Uri.file(r.p));
      } else if (m.t === "saveAll") {
        const when = stamp(), n = { none: 0, diff: 0, same: 0, fail: 0 };
        const files = (await json("/api/state")).files.map((f) => f[0]);
        if (host && base === local()) throw new Error("내가 공유하는 폴더입니다. 받을 필요가 없습니다");
        for (let i = 0; i < files.length; i++) {
          try { n[(await save(files[i], when)).was]++; } catch (e) { n.fail++; }
          if (i % 5 === 4) post({ t: "progress", done: i + 1, total: files.length });
        }
        post({ t: "savedAll", n, total: files.length, backup: n.diff ? BACKUP + "/" + when : "" });
      } else if (m.t === "copy") {
        await vscode.env.clipboard.writeText(String(m.text));
        post({ t: "copied", id: m.id || 0 });
      } else if (m.t === "link") {
        if (/^https?:\/\/\S+$/i.test(String(m.url))) await vscode.env.openExternal(vscode.Uri.parse(m.url));
      } else if (/^host/.test(m.t)) {
        // 공유 켜고 끄기는 강사용에서만, 그리고 주소 넣는 화면이나 내 공유 화면에서 온 것만 받는다
        // (다른 사람 서버가 준 화면이 내 폴더를 공유하게 만들 수 없게)
        if (!instructor) { if (m.t === "host") post({ t: "host", none: true }); return; }
        if (mode === "page" && !(host && base === local())) return;
        if (m.t === "host") await hostStatus();
        else if (m.t === "hostStart" && mode === "shell") await hostStart(m.port, m.dir);
        else if (m.t === "hostStop") await hostStop();
        else if (m.t === "hostResume" && mode === "shell" && host && (await mine())) { base = local(); await show(null); }
        else if (m.t === "hostOpen" && host && (await mine())) await vscode.env.openExternal(vscode.Uri.parse(`http://localhost:${host.port}/#admin=${host.token}`));
      }
    } catch (e) {
      post({ t: "error", for: m.t, path: m.path || "", message: e && e.message ? e.message : String(e) });
    }
  }
  async function connect(url) {
    let u = String(url || "").trim();
    if (u && !/^https?:\/\//i.test(u)) u = "http://" + u;
    const old = base;
    base = u.replace(/#.*$/, "").replace(/\/+$/, "");
    try { await json("/api/state"); } catch (e) { base = old; throw e; }   // 안 되면 주소를 바꾸지 않는다
    await context.globalState.update("server", base);
    await context.globalState.update("lastServer", base);
    await show(null);
  }

  context.subscriptions.push(vscode.window.registerWebviewViewProvider("liveCode.view", {
    resolveWebviewView(v) {
      view = v;
      v.webview.options = { enableScripts: true };
      v.webview.onDidReceiveMessage(onMessage);
      v.webview.html = media("shell.html").replace("<body>", '<body class="wait">');   // 서버에 묻는 동안 빈 화면
      mode = "shell";
      show().catch(() => {});
    },
  }), { dispose: stop }, { dispose: () => quit() });
  process.once("exit", () => quit());
}

module.exports = { activate, deactivate() { quit(); } };
