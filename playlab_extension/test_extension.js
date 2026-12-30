// 확장(extension.js)의 Node 쪽 시험. PlayLab 없이 가짜 vscode로 돌린다.
//   node playlab_extension/test_extension.js      (uv가 있어야 한다. 시험용 서버를 직접 띄우고 끈다)
// 화면이 실제로 그려지는지는 여기서 보지 않는다. dev_preview.js로 브라우저에서 본다.
const Module = require("node:module"), path = require("node:path"), fs = require("node:fs"), os = require("node:os");
const { spawn } = require("node:child_process"), http = require("node:http"), net = require("node:net");

const here = __dirname, tmp = fs.mkdtempSync(path.join(os.tmpdir(), "lc-ext-"));
process.env.LIVE_CODE_EXT_UPDATE = "0";   // 스스로 업데이트는 맨 끝에서 따로 본다(가짜 받는 곳으로)
process.env.LIVE_CODE_EXT_BAR = "0";   // 시험 중에는 막대 창을 띄우지 않는다. 막대가 쓰는 주소만 본다
const share = path.join(tmp, "share"), ws = path.join(tmp, "student"), data = path.join(tmp, "data");
fs.mkdirSync(path.join(share, "src"), { recursive: true }); fs.mkdirSync(ws); fs.mkdirSync(data);
fs.writeFileSync(path.join(share, "src", "app.py"), "a = 1\nb = 2\n");
fs.writeFileSync(path.join(share, "note.md"), "# 메모\n");
fs.writeFileSync(path.join(share, ".env"), "SECRET=1\n");
const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==";
fs.writeFileSync(path.join(share, "nb.ipynb"), JSON.stringify({ cells: [{ cell_type: "code", metadata: {}, source: "x", execution_count: 1,
  outputs: [{ output_type: "display_data", metadata: {}, data: { "image/png": PNG } }] }], metadata: {}, nbformat: 4, nbformat_minor: 5 }));
// 라이브러리를 CDN에서 다시 받지 않게, 이 PC에 받아 둔 것이 있으면 시험용 저장 위치에 옮겨 둔다
const libs = path.join(process.env.XDG_CACHE_HOME || path.join(os.homedir(), ".cache"), "live_code", "lib");
if (fs.existsSync(libs)) fs.cpSync(libs, path.join(data, "lib"), { recursive: true });

const sent = [], state = {}, shown = [], clip = [], opened = []; let handler, html = "", active = "", onActive = () => {};
const view = { webview: { options: {}, onDidReceiveMessage: (f) => (handler = f), postMessage: (m) => sent.push(m), set html(v) { html = v; }, get html() { return html; } } };
const ran = [];
const vscode = { commands: { executeCommand: async (id) => { ran.push(id); } }, Uri: { file: (p) => ({ fsPath: p }), parse: (u) => u }, workspace: { workspaceFolders: [{ uri: { fsPath: ws } }] },
  env: { clipboard: { writeText: async (t) => clip.push(t), readText: async () => clip[clip.length - 1] || "" }, openExternal: async (u) => opened.push(String(u)) },
  window: { registerWebviewViewProvider: (id, p) => (p.resolveWebviewView(view), { dispose() {} }), showTextDocument: async (u) => shown.push(u.fsPath),
    get activeTextEditor() { return active ? { document: { fileName: active } } : undefined; }, onDidChangeActiveTextEditor: (f) => ((onActive = f), { dispose() {} }) } };
const load = Module._load; Module._load = function (r, ...a) { return r === "vscode" ? vscode : load.call(this, r, ...a); };
const newCtx = () => ({ subscriptions: [], extensionPath: here, globalStorageUri: { fsPath: path.join(tmp, "store") }, globalState: { get: (k, d) => state[k] ?? d, update: async (k, v) => (state[k] = v) } });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, what, ms = 8000) { const end = Date.now() + ms; for (;;) { const v = await fn(); if (v) return v; if (Date.now() > end) throw new Error("기다리다 끝남: " + what); await sleep(50); } }
const last = (t) => sent.filter((m) => m.t === t).pop();
const count = (t) => sent.filter((m) => m.t === t).length;
async function next(t, run) { const n = count(t); await run(); return until(() => count(t) > n && last(t), t); }
let failed = 0, passed = 0;
const ok = (c, name) => { console.log((c ? "PASS " : "FAIL ") + name); if (c) passed++; else failed++; };
const freePort = () => new Promise((res) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); }); });
const status = (port) => new Promise((res) => http.get(`http://127.0.0.1:${port}/api/status`, (r) => { let b = ""; r.on("data", (c) => (b += c)); r.on("end", () => { try { res(JSON.parse(b)); } catch (e) { res(null); } }); }).on("error", () => res(null)));
// 편집기 탭이 하는 것처럼 다리(확장이 127.0.0.1에 연 주소)에 묻는다
let px = 0, key = "";
async function tab(route, o = {}) { const r = await fetch(`http://127.0.0.1:${px}${route}`, o); const text = await r.text(); let j = null; try { j = JSON.parse(text); } catch (e) { /* 글 */ } return { status: r.status, type: r.headers.get("content-type") || "", text, j }; }
const lc = (name, body, k = key) => tab("/__lc/" + name, { method: body ? "POST" : "GET", headers: { "X-LC-Key": k, "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
const cfgOf = (h) => JSON.parse(/const C = (\{.*?\}), g = /.exec(h)[1]);
const isPage = (h) => h.includes('id="lcx"') && h.includes("const store=");
const isIdle = (h) => h.includes("<b>Live Code</b>") && !h.includes('id="lcx"');
async function start(ctx, ext) { process.env.LIVE_CODE_EXT_PORT = String(await freePort()); const api = ext.activate(ctx); px = await api.ready; key = api.key; return api; }

(async () => {
  const port = await freePort();
  const srv = spawn("uv", ["run", "--no-project", path.join(here, "..", "live_code.py"), share, "--port", String(port), "--data-dir", data],
    { env: { ...process.env, LIVE_CODE_ADMIN: "tok", PYTHONIOENCODING: "utf-8" }, stdio: "ignore" });
  let ctx = newCtx(), ext;
  try {
    for (let i = 0; ; i++) { if (await status(port)) break; if (i > 150) throw new Error("시험용 서버가 뜨지 않음"); await sleep(100); }

    // ── 학생용 ──
    ext = require(path.join(here, "extension.js")); let api = await start(ctx, ext);
    ok(html.includes('id="hstart"') && html.includes('id="copen"') && !html.includes("__LC_CFG__"), "옆 막대는 확장이 가진 화면");
    const st0 = await next("state", () => handler({ t: "ready" })); ok(st0.folder === ws && st0.instructor === false && st0.base === "", "처음: 연결 안 됨, 실습 폴더 전달, 학생용");
    ok((await until(() => last("host"), "host")).none === true, "학생용에는 공유 켜고 끄기가 없음");
    await handler({ t: "hostStart", port: 1, dir: "" }); await handler({ t: "hostPoint", n: 1 }); await handler({ t: "hostMsg", kind: "text", text: "x" }); await sleep(300); ok(!state.host && !count("done") && !count("error"), "학생용은 공유 시작과 강사 기능을 받지 않음");
    const b0 = await lc("host/state"); ok(b0.status === 400 && /강사용/.test(b0.j.message), "학생용은 막대 창의 요청을 받지 않음");
    const tf = api.tabFile(); await until(() => fs.existsSync(tf), "탭 파일");
    const tabHtml = fs.readFileSync(tf, "utf8");
    ok(tf.startsWith(path.join(tmp, "store")) && tabHtml.includes(`http://127.0.0.1:${px}`) && !tabHtml.includes("__PORT__") && !tabHtml.includes(key), "탭 파일: 실습 폴더 밖에 두고, 다리 주소만 들어 있음(열쇠 없음)");
    ok(isIdle((await tab("/")).text) && (await tab("/api/state")).status === 503, "연결 전: 탭에는 기다리는 화면");
    ok((await tab("/__lc/ping")).status === 204, "다리가 떠 있는지 묻는 주소");
    const bad = await next("error", () => handler({ t: "connect", url: "127.0.0.1:1" })); ok(bad.for === "connect" && !state.server && shown.length === 0, "없는 주소는 연결하지 않고 알림: " + bad.message);

    const rev0 = (await lc("info")).j.rev;
    const st1 = await next("state", () => handler({ t: "connect", url: `127.0.0.1:${port}/#admin=abc` }));
    ok(state.server === `http://127.0.0.1:${port}` && st1.base === state.server && st1.mine === false && st1.host === `127.0.0.1:${port}`, "연결하면 주소를 기억하고 옆 막대에 알림");
    ok(shown.length === 1 && shown[0] === tf, "연결하면 탭 파일을 편집기에 엶");
    const inf = (await lc("info")).j; ok(inf.rev > rev0 && inf.on === true, "연결이 바뀌면 번호가 올라감(열린 탭이 다시 읽는다)");
    const page = (await tab("/")).text, cfg = cfgOf(page);
    ok(isPage(page) && page.indexOf('id="lcx"') > page.indexOf("const store="), "탭: 서버의 웹 화면 그대로, 맨 아래에 받기 막대");
    ok(cfg.key === key && cfg.base === state.server && cfg.mine === false && cfg.folder === true && !page.includes('replaceState(null,"","#admin='), "막대 설정: 열쇠, 서버 주소, 강사 토큰 없음");

    const stt = await tab("/api/state"); ok(stt.status === 200 && stt.j.files.length === 3, "요청 전달: 파일 목록");
    ok((await tab("/api/raw?path=" + encodeURIComponent(".env"))).status === 404, "요청 전달: 공유에서 빠지는 파일은 404");
    const J = { "Content-Type": "application/json" };
    ok((await tab("/api/msg", { method: "POST", headers: J, body: JSON.stringify({ kind: "text", text: "x" }) })).status === 403, "강사 토큰 없이는 팝업을 못 보냄");
    ok((await tab("/api/msg", { method: "POST", headers: { ...J, "X-Admin": "tok" }, body: JSON.stringify({ kind: "code", text: "print(1)", lang: "python" }) })).status === 200, "강사 토큰이 있으면 보냄(머리말과 본문 전달)");
    ok((await tab("/api/msgs")).j.msgs[0].text === "print(1)", "팝업 메시지를 받음");
    const img = (await tab("/api/doc?path=nb.ipynb")).j.cells[0].o[0];
    const bl = await fetch(`http://127.0.0.1:${px}/api/blob?h=${img.h}&path=nb.ipynb`); ok(bl.status === 200 && /^image\/png/.test(bl.headers.get("content-type")) && (await bl.arrayBuffer()).byteLength > 50, "노트북 그림 출력을 받아 옴");
    if (fs.existsSync(path.join(data, "lib", "KaTeX"))) { const w = await fetch(`http://127.0.0.1:${px}/lib/KaTeX/0.16.9/fonts/KaTeX_Main-Regular.woff2`); ok(w.status === 200 && (await w.arrayBuffer()).byteLength > 1000, "수식 글꼴을 받아 옴"); }

    // 실시간 알림(/events)이 끊기지 않고 흘러온다
    const ac = new AbortController(), ev = await fetch(`http://127.0.0.1:${px}/events?c=t1&n=${encodeURIComponent("시험")}`, { signal: ac.signal });
    let got = ""; const rd = ev.body.getReader(), dec = new TextDecoder();
    (async () => { try { for (;;) { const { done, value } = await rd.read(); if (done) break; got += dec.decode(value); } } catch (e) { /* 닫음 */ } })();
    await until(() => got.includes("data:"), "첫 알림"); ok(/^text\/event-stream/.test(ev.headers.get("content-type")), "실시간 알림 연결, 첫 알림을 받음");
    fs.writeFileSync(path.join(share, "src/app.py"), "a = 1\nb = 22\nc = 3\n");
    await until(() => got.includes("src/app.py"), "저장 알림"); ok(true, "강사가 저장하면 알림이 옴");
    ok(JSON.stringify((await tab("/api/doc?path=src/app.py")).j.chg) === "[[2,3]]", "바뀐 줄 정보");
    ac.abort();

    // 받기 (열쇠가 있어야 한다)
    ok((await lc("info", null, "")).status === 403 && (await lc("save", { path: "src/app.py" }, "x".repeat(32))).status === 403 && !fs.existsSync(path.join(ws, "src")), "열쇠 없이는 받기를 시킬 수 없음");
    ok((await new Promise((res) => http.get({ host: "127.0.0.1", port: px, path: "/__lc/info", headers: { "X-LC-Key": key, Host: "evil.example:80" } }, (r) => { r.resume(); res(r.statusCode); }).on("error", () => res(0)))) === 403, "다른 이름으로 들어온 요청은 받지 않음");
    ok((await lc("local?path=src/app.py")).j.local === "none", "내 폴더에 없음");
    let s = (await lc("save", { path: "src/app.py", show: true })).j;
    ok(s.was === "none" && !s.backup && fs.readFileSync(path.join(ws, "src/app.py"), "utf8") === "a = 1\nb = 22\nc = 3\n" && shown.length === 2 && shown[1] === path.join(ws, "src", "app.py"), "새 파일로 받고 편집기에 엶");
    ok((await lc("save", { path: "src/app.py" })).j.was === "same", "같은 내용이면 건드리지 않음");
    fs.writeFileSync(path.join(ws, "src/app.py"), "내가 고친 내용\n");
    ok((await lc("local?path=src/app.py")).j.local === "diff", "내가 고치면 내 파일과 다름");
    s = (await lc("save", { path: "src/app.py" })).j;
    ok(s.was === "diff" && fs.readFileSync(path.join(ws, s.backup), "utf8") === "내가 고친 내용\n" && fs.readFileSync(path.join(ws, "src/app.py"), "utf8") === "a = 1\nb = 22\nc = 3\n", "다르면 백업 뒤 덮어씀");
    for (const p of ["../evil.py", "/etc/x", "src/../../evil.py", "src\\..\\x.py", ".live_code_backup/x.py", ".env"]) { const e = await lc("save", { path: p }); ok(e.status === 400 && e.j.message, "거절: " + p + " → " + e.j.message); }
    ok(!fs.existsSync(path.join(tmp, "evil.py")) && !fs.existsSync(path.join(ws, ".env")), "폴더 밖에 쓰지 않고 빠지는 파일도 받지 않음");
    fs.writeFileSync(path.join(ws, "note.md"), "내 메모\n");
    const all = (await lc("saveAll", {})).j;
    ok(all.n.none === 1 && all.n.diff === 1 && all.n.same === 1 && all.n.fail === 0 && fs.existsSync(path.join(ws, all.backup, "note.md")) && fs.existsSync(path.join(ws, "nb.ipynb")), "전체 받기: 새로 1, 덮어씀 1, 그대로 1");
    // 엑셀: 20MB가 넘어도 받고, 같은지는 내용을 다시 받지 않고 안다. 글로 못 여는 파일은 다른 방법으로 연다
    const big = require("node:crypto").randomBytes(21_000_000); fs.writeFileSync(path.join(share, "big.xlsx"), big);
    await until(async () => (await tab("/api/sum?path=big.xlsx")).status === 200, "엑셀");
    const show0 = vscode.window.showTextDocument, exec0 = vscode.commands.executeCommand; let viaCmd = "";
    vscode.window.showTextDocument = async () => { throw new Error("binary"); };
    vscode.commands.executeCommand = async (c, u) => { if (c === "vscode.open") viaCmd = u.fsPath; };
    const xs = await lc("save", { path: "big.xlsx", show: true });
    vscode.window.showTextDocument = show0; vscode.commands.executeCommand = exec0;
    ok(xs.status === 200 && xs.j.was === "none" && fs.readFileSync(path.join(ws, "big.xlsx")).equals(big) && viaCmd === path.join(ws, "big.xlsx"), "엑셀: 20MB가 넘어도 받고 열기까지 됨");
    ok((await lc("local?path=big.xlsx")).j.local === "same" && (await lc("save", { path: "big.xlsx" })).j.was === "same", "엑셀: 내 폴더의 것과 같은지 앎");
    fs.appendFileSync(path.join(ws, "big.xlsx"), "x"); ok((await lc("local?path=big.xlsx")).j.local === "diff", "엑셀: 달라지면 다르다고 앎");
    fs.rmSync(path.join(share, "big.xlsx")); fs.rmSync(path.join(ws, "big.xlsx"));
    { // 폴더 받기: 고른 폴더의 파일만, 없는 폴더는 거절
      const st = (await (await fetch(`http://127.0.0.1:${port}/api/state`)).json()).files.map((f) => f[0]), inDir = st.filter((f) => f.includes("/"));
      const d = inDir.length ? inDir[0].slice(0, inDir[0].lastIndexOf("/")) : null;
      if (d) { const r = (await lc("saveDir", { dir: d })).j; ok(r.total === st.filter((f) => f.startsWith(d + "/")).length && r.n.fail === 0, "폴더 받기: " + d + " " + r.total + "개만"); }
      for (const bad of ["", "nope", ".."]) ok((await lc("saveDir", { dir: bad })).status === 400, "폴더 받기 거절: '" + bad + "'");
    }
    await lc("copy", { text: "print(1)" }); ok(clip[0] === "print(1)", "복사");
    ok((await lc("stop", {})).status === 403, "학생용은 공유 중지를 받지 않음");
    await handler({ t: "browser" }); ok(opened.length === 1 && opened[0] === state.server + "/", "탭 대신 브라우저로 열기");
    await handler({ t: "openTab" }); ok(shown.length === 3 && shown[2] === tf, "화면 열기: 탭 파일을 다시 엶");

    const rev1 = (await lc("info")).j.rev;
    ok((await lc("bye", {})).status === 200, "탭의 연결 끊기");
    await until(() => state.server === "", "끊김"); const inf2 = (await lc("info")).j;
    ok(inf2.rev > rev1 && inf2.on === false && isIdle((await tab("/")).text) && state.lastServer === `http://127.0.0.1:${port}`, "연결 끊기: 탭은 기다리는 화면으로, 주소는 기억");
    ok((await next("state", () => handler({ t: "ready" }))).last === state.lastServer, "지난 주소를 칸에 채워 줌");
    // 서버가 죽은 주소가 남아 있으면 탭에 알리고 다시 붙는다
    state.server = "http://127.0.0.1:1";
    for (const x of ctx.subscriptions) x.dispose();
    ctx = newCtx(); api = await start(ctx, ext);
    const dead = (await tab("/")).text; ok(isIdle(dead) && dead.includes("답하지 않습니다"), "서버가 답하지 않으면 탭에 알림");
    ok(fs.readFileSync(tf, "utf8").includes(`http://127.0.0.1:${px}`), "다리 번호가 바뀌면 탭 파일도 따라 바뀜");
    state.server = "";
    for (const x of ctx.subscriptions) x.dispose();

    // ── 강사용 ──
    process.env.LIVE_CODE_EXT_ROLE = "instructor"; process.env.LIVE_CODE_EXT_DATA = data;
    ctx = newCtx(); api = await start(ctx, ext);
    fs.mkdirSync(path.join(ws, "02_shared", "day1"), { recursive: true }); fs.mkdirSync(path.join(ws, "01_lecture")); fs.mkdirSync(path.join(ws, ".git"));
    fs.writeFileSync(path.join(ws, "02_shared", "day1", "a.py"), "x = 1\n"); fs.writeFileSync(path.join(ws, "01_lecture", "secret.md"), "강사만\n");
    sent.length = 0;
    ok((await next("state", () => handler({ t: "ready" }))).instructor === true, "강사용");
    const off = await until(() => last("host") && !last("host").none && last("host"), "host");
    ok(off.on === false && off.folder === ws && off.dirs.includes("02_shared") && off.dirs.includes("02_shared/day1") && off.dirs.includes("01_lecture") && !off.dirs.includes(".git") && !off.dirs.some((d) => d.startsWith(".live_code_backup")), "강사: 꺼져 있고 공유할 폴더 후보가 옴");
    for (const b of [undefined, "../share", "nope"]) { const e = await next("error", () => handler({ t: "hostStart", port: 1, dir: b })); ok(e.for === "hostStart", "강사: 거절 " + b + " → " + e.message); }
    const hp = await freePort(), nShown = shown.length;
    await handler({ t: "hostStart", port: hp, dir: "02_shared" });
    const hpage = (await tab("/")).text, hcfg = cfgOf(hpage), tok = state.host.token;
    ok(isPage(hpage) && state.host.pid > 0 && state.server === "http://127.0.0.1:" + hp && state.hostPort === hp && shown.length === nShown, "강사: 공유를 시작해도 탭은 열지 않음(강사 기능은 옆 막대)");
    await handler({ t: "hostResume" }); ok(shown.length === nShown + 1 && shown[nShown] === api.tabFile(), "강사: 강사 화면 탭을 누르면 탭 파일을 엶");
    ok(hcfg.mine === true && tok.length >= 20 && hpage.includes(`"#admin=${tok}"`) && hpage.indexOf("#admin=") < hpage.indexOf("const store="), "강사: 탭이 강사 화면으로 열림(토큰은 다리가 넣어 줌)");
    ok(!fs.readFileSync(tf, "utf8").includes(tok), "강사: 토큰은 탭 파일에 적지 않음(화면에 비치지 않게)");
    ok(last("state").mine === true && (await until(() => last("host") && last("host").on && last("host"), "host on")).join, "강사: 옆 막대에 공유 중과 학생 주소");
    ok((await status(hp)).root === "02_shared" && state["hostDir:" + ws] === "02_shared", "강사: 고른 폴더만 공유됨");
    const fl = (await tab("/api/state")).j.files.map((f) => f[0]); ok(fl.length === 1 && fl[0] === "day1/a.py", "강사: 고르지 않은 폴더(01_lecture)는 보이지 않음");
    ok((await tab("/api/admin", { headers: { "X-Admin": tok } })).text === '{"ok":true}' && (await tab("/api/admin", { headers: { "X-Admin": "tok" } })).text === '{"ok":false}', "강사: 내 토큰만 강사로 인정");
    ok((await tab("/api/pause", { method: "POST", headers: { ...J, "X-Admin": tok }, body: '{"on":true}' })).status === 200 && (await status(hp)).paused === true, "강사: 탭에서 일시정지");
    const se = await lc("save", { path: "day1/a.py" }); ok(se.status === 400 && /받을 필요/.test(se.j.message) && !fs.existsSync(path.join(ws, "day1")), "강사: 내가 공유하는 파일은 내 폴더에 다시 받지 않음");
    await handler({ t: "browser" }); ok(opened[opened.length - 1] === `http://localhost:${hp}/#admin=${tok}`, "강사: 브라우저로 열면 강사용 주소");
    await tab("/api/pause", { method: "POST", headers: { ...J, "X-Admin": tok }, body: '{"on":false}' });
    // 편집기에서 바로 쓰는 강사 기능
    const hostOn = () => until(() => { const h = last("host"); return h && h.on && h; }, "host on");
    const stNow = async () => (await tab("/api/state")).j;
    await handler({ t: "hostPause", on: true }); ok((await status(hp)).paused === true && (await hostOn()).paused === true, "강사: 옆 막대에서 일시정지");
    await handler({ t: "hostPause", on: false }); ok((await status(hp)).paused === false, "강사: 옆 막대에서 공유 재개");
    await handler({ t: "hostEnv", on: true }); ok((await status(hp)).env === true && (await hostOn()).env === true, "강사: 옆 막대에서 .env 공유 켬");
    await handler({ t: "hostEnv", on: false }); ok((await status(hp)).env === false && (await hostOn()).env === false, "강사: 옆 막대에서 .env 공유 끔");
    let e1 = await next("error", () => handler({ t: "hostPoint" })); ok(/파일을 먼저/.test(e1.message), "강사: 열린 파일이 없으면 여기 보세요를 보내지 않음");
    fs.writeFileSync(path.join(ws, "02_shared", "day1", "a.py"), "import os\n\ndef f(x):\n    y = x + 1\n    return y\n\nprint(f(1))\n");
    fs.writeFileSync(path.join(ws, "02_shared", "day1", "n.ipynb"), JSON.stringify({ cells: [{ cell_type: "markdown", metadata: {}, source: ["# 제목\n", "설명"] }, { cell_type: "code", metadata: {}, source: "a = 1\nb = 2", outputs: [], execution_count: null }, { cell_type: "code", metadata: {}, source: ["c = a + b\n", "print(c)"], outputs: [], execution_count: null }], metadata: {}, nbformat: 4, nbformat_minor: 5 }));
    await until(async () => (await stNow()).files.length === 2, "새 파일이 공유에 보임");
    active = path.join(ws, "01_lecture", "secret.md"); clip.push("강사만");
    e1 = await next("error", () => handler({ t: "hostPoint" })); ok(/공유 폴더 밖/.test(e1.message) && !(await stNow()).point, "강사: 공유 폴더 밖의 파일은 여기 보세요를 보내지 않음");
    active = path.join(ws, "02_shared", "day1", "a.py"); onActive();
    ok((await until(() => { const h = last("host"); return h && h.file === "day1/a.py" && h; }, "열린 파일")).follow === false, "강사: 옆 막대에 편집기의 열린 파일이 보임");
    clip.push("    y = x + 1\r\n    return y\r\n");
    let d1 = await next("done", () => handler({ t: "hostPoint" })); let pt = (await stNow()).point;
    ok(pt && pt.path === "day1/a.py" && pt.n === 4 && /4줄/.test(d1.message), "강사: 복사한 부분이 있는 줄로 여기 보세요 (" + d1.message + ")");
    ok((await hostOn()).point.n === 4, "강사: 옆 막대에 보내는 중인 자리가 보임");
    clip.push("print(f(1))"); await next("done", () => handler({ t: "hostPoint" })); ok((await stNow()).point.n === 7, "강사: 한 줄만 복사해도 찾음");
    clip.push("없는 글"); e1 = await next("error", () => handler({ t: "hostPoint" })); ok(/찾지 못했습니다/.test(e1.message) && (await stNow()).point.n === 7, "강사: 못 찾으면 알리고 앞의 것을 그대로 둠");
    await next("done", () => handler({ t: "hostPoint", n: 3 })); ok((await stNow()).point.n === 3, "강사: 줄 번호로 여기 보세요");
    await next("done", () => handler({ t: "hostPoint", clear: true })); ok((await stNow()).point === null, "강사: 여기 보세요 지우기");
    active = path.join(ws, "02_shared", "day1", "n.ipynb"); clip.push("c = a + b");
    d1 = await next("done", () => handler({ t: "hostPoint" })); pt = (await stNow()).point;
    ok(pt.path === "day1/n.ipynb" && pt.n === 3 && /3번째 셀/.test(d1.message), "강사: 노트북은 복사한 글이 있는 셀로 (" + d1.message + ")");
    clip.push("설명"); await next("done", () => handler({ t: "hostPoint" })); ok((await stNow()).point.n === 1, "강사: 마크다운 셀도 찾음");
    await handler({ t: "hostFollow", on: true }); ok(state.follow === true, "강사: 파일 따라 알리기 켬");
    active = path.join(ws, "02_shared", "day1", "a.py"); onActive();
    await until(async () => { const q2 = (await stNow()).point; return q2 && q2.path === "day1/a.py" && q2.n === 1; }, "따라 알리기"); ok(true, "강사: 편집기에서 파일을 옮기면 학생에게 그 파일을 알림");
    await handler({ t: "hostFollow", on: false }); active = path.join(ws, "02_shared", "day1", "n.ipynb"); onActive(); await sleep(900);
    ok((await stNow()).point.path === "day1/a.py", "강사: 끄면 알리지 않음");
    d1 = await next("done", () => handler({ t: "hostMsg", kind: "code", text: "print('안녕')", lang: "python" }));
    const ms = (await tab("/api/msgs")).j.msgs; ok(ms.length === 1 && ms[0].text === "print('안녕')" && ms[0].kind === "code", "강사: 옆 막대에서 팝업 메시지 보냄");
    e1 = await next("error", () => handler({ t: "hostMsg", kind: "link", text: "주소 아님" })); ok(e1.for === "hostMsg" && /링크/.test(e1.message), "강사: 서버가 거절하면 그 문구를 보여 줌: " + e1.message);
    active = path.join(ws, "02_shared", "day1", "a.py");
    ok((await next("hostFile", () => handler({ t: "hostFile" }))).text.startsWith("import os"), "강사: 열린 파일 내용을 팝업 칸에 넣음");
    // 막대 창과 단축키가 쓰는 주소
    ok((await lc("host/state", null, "x")).status === 403, "막대: 열쇠 없이는 받지 않음");
    let bs = (await lc("host/state")).j; ok(bs.on === true && bs.paused === false && bs.file === "day1/a.py" && bs.follow === false, "막대: 지금 상태를 줌");
    clip.push("def f(x):"); let br = await lc("host/point", {}); ok(br.status === 200 && /3줄/.test(br.j.message) && (await stNow()).point.n === 3, "막대: 복사한 부분으로 여기 보세요 (" + br.j.message + ")");
    bs = (await lc("host/state")).j; ok(bs.note && bs.note.kind === "ok" && /3줄/.test(bs.note.text) && bs.point.n === 3, "막대: 방금 한 일이 상태에 남음");
    clip.push("없는 글"); br = await lc("host/point", {}); ok(br.status === 400 && /찾지 못했습니다/.test(br.j.message) && (await lc("host/state")).j.note.kind === "err", "막대: 못 찾으면 이유를 알림");
    br = await lc("host/pause", { toggle: true }); ok(/일시정지/.test(br.j.message) && (await status(hp)).paused === true, "막대: 일시정지 켬");
    br = await lc("host/pause", { toggle: true }); ok((await status(hp)).paused === false, "막대: 한 번 더 누르면 재개");
    await lc("host/msg", { text: "https://example.com/a" }); await lc("host/msg", { text: "# 제목\n- 하나" });
    const bm = (await tab("/api/msgs")).j.msgs.map((x) => x.kind); ok(bm.includes("link") && bm.includes("md"), "막대: 팝업 종류를 내용을 보고 고름 (" + bm.join(",") + ")");
    ok((await lc("host/poll")).j.poll === null, "막대: 보낸 투표가 없으면 비어 있음");
    br = await lc("host/msg", { kind: "poll", text: "질문", opts: ["가"] }); ok(br.status === 400 && /2개/.test(br.j.message), "막대: 투표가 잘못되면 이유를 알림");
    br = await lc("host/msg", { kind: "poll", text: "질문", opts: ["가", "나"], multi: true, secs: 60 }); let po = (await lc("host/poll")).j.poll;
    ok(/투표를 보냈/.test(br.j.message) && po.open && po.multi && po.left > 50000 && po.counts.join() === "0,0" && po.who.length === 2, "막대: 투표를 보내고 결과를 봄");
    ok(await until(() => { const h = last("host"); return h && h.poll && h.poll.id === po.id; }, "투표 결과"), "강사: 옆 막대에도 투표 결과가 보임");
    await next("done", () => handler({ t: "hostPollEnd", id: po.id })); ok((await lc("host/poll")).j.poll.open === false, "강사: 옆 막대에서 투표 끝내기");
    await next("done", () => handler({ t: "hostMsg", kind: "poll", text: "둘째", opts: ["1", "2"] })); po = (await lc("host/poll")).j.poll;
    await lc("host/pollend", { id: po.id }); po = (await lc("host/poll")).j.poll; ok(po.text === "둘째" && po.open === false && !po.multi, "막대: 투표 끝내기");
    br = await lc("host/msg", { kind: "quiz", text: "# 문제", opts: ["가", "나"] }); po = (await lc("host/poll")).j.poll;
    ok(/문제를 냈/.test(br.j.message) && po.kind === "quiz" && po.counts.join() === "0,0", "막대: 객관식 문제를 내고 결과를 봄");
    await next("done", () => handler({ t: "hostMsg", kind: "short", text: "왜?" })); po = (await lc("host/poll")).j.poll;
    ok(po.kind === "short" && po.open && Array.isArray(po.answers), "강사: 옆 막대에서 주관식 문제를 냄");
    await lc("host/pollend", { id: po.id }); ok((await lc("host/poll")).j.poll.open === false, "막대: 문제 끝내기");
    ok((await lc("host/roster")).j.names.length === 0, "막대: 명단이 비어 있음");
    br = await lc("host/roster", { add: "가나, 다라" }); ok(/추가/.test(br.j.message) && (await lc("host/roster")).j.names.join() === "가나,다라", "막대: 명단에 이름 추가");
    br = await lc("host/roster", { rename: ["가나", "다라"] }); ok(br.status === 400 && /이미/.test(br.j.message), "막대: 명단에 있는 이름으로는 못 고침");
    await next("done", () => handler({ t: "hostRoster", rename: ["가나", "마바"] }));
    ok(await until(() => { const h = last("host"); return h && h.roster && h.roster.names.join() === "마바,다라"; }, "명단"), "강사: 옆 막대에서 이름을 고침");
    await lc("host/roster", { names: [] }); ok((await lc("host/roster")).j.names.length === 2, "막대: 명단을 통째로 바꾸는 요청은 넘기지 않음");
    for (const n of ["마바", "다라"]) await next("done", () => handler({ t: "hostRoster", del: n })); ok((await lc("host/roster")).j.names.length === 0, "강사: 옆 막대에서 이름을 삭제함");
    await lc("host/follow", { on: true }); ok(state.follow === true && (await lc("host/state")).j.follow === true, "막대: 따라가기 켬"); await lc("host/follow", { on: false });
    ok((await lc("host/point", { clear: true })).status === 200 && (await stNow()).point === null, "막대: 여기 보세요 지우기");
    // 단축키용: host_bar.pyw --do … 는 막대가 적어 둔 주소로 한 가지 일을 시킨다
    const bdir = path.join(tmp, "bar"); fs.mkdirSync(bdir); fs.writeFileSync(path.join(bdir, "bar.json"), JSON.stringify({ port: px, key }));
    // 다리가 이 프로세스 안에 있으므로 기다리는 동안 멈추면 안 된다(spawnSync를 쓰면 다리가 답하지 못한다)
    const barDo = (what) => new Promise((res) => { const c = spawn("uv", ["run", "--no-project", path.join(here, "host_bar.pyw"), "--do", what], { env: { ...process.env, LIVE_CODE_BAR_DIR: bdir, PYTHONUTF8: "1" }, stdio: ["ignore", "pipe", "ignore"] });
      let out = ""; c.stdout.setEncoding("utf8"); c.stdout.on("data", (d) => (out += d)); c.on("close", (code) => res({ status: code, stdout: out })); });
    clip.push("print(f(1))"); let bx = await barDo("point"); ok(bx.status === 0 && /7줄/.test(bx.stdout) && (await stNow()).point.n === 7, "단축키: --do point (" + bx.stdout.trim() + ")");
    bx = await barDo("clear"); ok(bx.status === 0 && (await stNow()).point === null, "단축키: --do clear");
    clip.push("없는 글"); bx = await barDo("point"); ok(bx.status === 1 && /찾지 못했습니다/.test(bx.stdout), "단축키: 안 되면 이유를 찍고 1로 끝남");
    fs.rmSync(path.join(bdir, "bar.json")); bx = await barDo("pause"); ok(bx.status === 1 && /막대가 떠 있지/.test(bx.stdout) && (await status(hp)).paused === false, "단축키: 막대가 없으면 아무것도 하지 않음");
    e1 = await next("error", () => handler({ t: "connect", url: `127.0.0.1:${port}` })); ok(/학생용/.test(e1.message) && state.server === "http://127.0.0.1:" + hp, "강사용은 남의 공유에 연결하지 않음(학생용이 따로 있다)");
    const pid = state.host.pid;
    await handler({ t: "hostStart", port: hp, dir: "02_shared" }); ok(state.host.pid === pid, "강사: 공유 중에는 또 시작하지 않음");
    ok((await lc("stop", {})).status === 200, "강사: 탭의 공유 중지");
    await until(() => state.host === null, "중지");
    ok(state.server === "" && isIdle((await tab("/")).text), "강사: 공유 중지 → 탭은 기다리는 화면으로");
    ok((await until(() => sent.find((m) => m.t === "state" && m.note && m.note.text === "공유를 멈췄습니다"), "알림")), "강사: 멈췄다고 알림");
    await until(() => { try { process.kill(pid, 0); return false; } catch (e) { return true; } }, "서버 프로세스 끝남");
    ok((await status(hp)) === null, "강사: 중지하면 서버 프로세스가 끝나고 주소가 닫힘");
    ok((await status(port)) !== null, "강사: 다른 Live Code 서버는 건드리지 않음");
    // 쓰는 중인 포트(시험용 서버의 포트)로 시작하면 다음 번호에서 열린다
    await handler({ t: "hostStart", port, dir: "02_shared" });
    ok(state.host && state.host.port > port && state.host.port < port + 10, "강사: 포트가 쓰는 중이면 다음 번호로 엶 (" + (state.host && state.host.port) + ")");
    await handler({ t: "hostPoint", n: 1 }); await sleep(200);
    await handler({ t: "hostStop" }); await until(() => state.host === null, "중지 2");
    const nd = count("done"); await handler({ t: "hostPoint", n: 1 }); await handler({ t: "hostMsg", kind: "text", text: "x" }); await sleep(300);
    ok(count("done") === nd && state.server === "", "강사: 공유가 꺼져 있으면 강사 기능을 보내지 않음");
    ok((await lc("host/state")).j.on === false && (await lc("host/point", { n: 1 })).status === 400, "막대: 공유가 꺼져 있으면 꺼졌다고 알리고 보내지 않음");

    // ── 스스로 업데이트 ──
    // 확장을 임시 폴더에 복사해 거기서 돌리고, 가짜 받는 곳(이 PC의 주소)에서 새 버전을 받게 한다
    for (const x of ctx.subscriptions) x.dispose(); ext.deactivate(); await sleep(200);
    const U = require(path.join(here, "update.js")), zlib = require("node:zlib");
    const zip = (files) => {                                 // 시험용 zip 만들기
      const parts = [], cd = []; let off = 0;
      for (const [name, text, badCrc] of files) {
        const raw = Buffer.from(text), def = zlib.deflateRawSync(raw), nm = Buffer.from(name), crc = (U.crc32(raw) ^ (badCrc ? 1 : 0)) >>> 0;
        const lh = Buffer.alloc(30); lh.writeUInt32LE(0x04034b50, 0); lh.writeUInt16LE(20, 4); lh.writeUInt16LE(8, 8); lh.writeUInt32LE(crc, 14); lh.writeUInt32LE(def.length, 18); lh.writeUInt32LE(raw.length, 22); lh.writeUInt16LE(nm.length, 26);
        const ch = Buffer.alloc(46); ch.writeUInt32LE(0x02014b50, 0); ch.writeUInt16LE(20, 4); ch.writeUInt16LE(20, 6); ch.writeUInt16LE(8, 10); ch.writeUInt32LE(crc, 16); ch.writeUInt32LE(def.length, 20); ch.writeUInt32LE(raw.length, 24); ch.writeUInt16LE(nm.length, 28); ch.writeUInt32LE(off, 42);
        parts.push(lh, nm, def); cd.push(ch, nm); off += 30 + nm.length + def.length;
      }
      const c = Buffer.concat(cd), end = Buffer.alloc(22); end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(files.length, 8); end.writeUInt16LE(files.length, 10); end.writeUInt32LE(c.length, 12); end.writeUInt32LE(off, 16);
      return Buffer.concat([...parts, c, end]);
    };
    const extDir = path.join(tmp, "installed"); fs.mkdirSync(extDir);
    for (const f of ["extension.js", "update.js", "package.json", "media"]) fs.cpSync(path.join(here, f), path.join(extDir, f), { recursive: true });
    const cur = JSON.parse(fs.readFileSync(path.join(extDir, "package.json"), "utf8")), nextVer = "99.0.0";
    const pj = (o) => JSON.stringify({ ...cur, version: nextVer, ...o });
    const good = () => zip([["extension/package.json", pj({})], ["extension/extension.js", fs.readFileSync(path.join(here, "extension.js"), "utf8") + "\n// 새 버전\n"], ["extension/update.js", fs.readFileSync(path.join(here, "update.js"), "utf8")], ["extension/media/new.txt", "새 파일"], ["[Content_Types].xml", "<x/>"]]);
    const feed = { ver: nextVer, vsix: good(), hits: 0 };
    const up = http.createServer((q, r) => { feed.hits++; if (q.url === "/package.json") return r.end(JSON.stringify({ version: feed.ver })); if (q.url === `/live-code-viewer-${feed.ver}.vsix` && feed.vsix) return r.end(feed.vsix); r.statusCode = 404; r.end(); });
    await new Promise((res) => up.listen(0, "127.0.0.1", res));
    process.env.LIVE_CODE_EXT_UPDATE = "1"; process.env.LIVE_CODE_EXT_UPDATE_URL = `http://127.0.0.1:${up.address().port}`; delete process.env.LIVE_CODE_EXT_ROLE;
    const ctxAt = () => ({ ...newCtx(), extensionPath: extDir });
    const verNow = () => JSON.parse(fs.readFileSync(path.join(extDir, "package.json"), "utf8")).version;
    const fresh = async () => { for (const k of Object.keys(require.cache)) if (k.startsWith(extDir)) delete require.cache[k]; ctx = ctxAt(); ext = require(path.join(extDir, "extension.js")); return start(ctx, ext); };
    const stopExt = async () => { for (const x of ctx.subscriptions) x.dispose(); ext.deactivate(); await sleep(150); };
    try {
      ok(U.newer("0.8.0", "0.7.9") && U.newer("0.10.0", "0.9.9") && U.newer("1.0.0", "0.99.99") && !U.newer("0.7.3", "0.7.3") && !U.newer("0.7.2", "0.7.3"), "업데이트: 버전 비교");
      api = await fresh();
      feed.vsix = zip([["extension/package.json", pj({ name: "live-code-instructor" })], ["extension/extension.js", "x"]]);
      ok((await api.update(true)) === "error" && verNow() === cur.version && /다른 확장/.test(last("upd").text), "업데이트: 다른 확장의 설치 파일은 쓰지 않음");
      feed.vsix = zip([["extension/package.json", pj({})], ["extension/extension.js", "x"], ["extension/../../evil.txt", "x"]]);
      ok((await api.update(true)) === "error" && verNow() === cur.version && !fs.existsSync(path.join(tmp, "evil.txt")) && fs.readFileSync(path.join(extDir, "extension.js"), "utf8").length > 100, "업데이트: 폴더 밖으로 나가는 경로가 있으면 아무것도 쓰지 않음");
      feed.vsix = zip([["extension/package.json", pj({})], ["extension/extension.js", "x", true]]);
      ok((await api.update(true)) === "error" && verNow() === cur.version && /깨졌/.test(last("upd").text), "업데이트: 깨진 설치 파일은 쓰지 않음");
      feed.vsix = zip([["extension/package.json", pj({ version: "98.0.0" })], ["extension/extension.js", "x"]]);
      ok((await api.update(true)) === "error" && verNow() === cur.version, "업데이트: 안의 버전이 알린 버전과 다르면 쓰지 않음");
      feed.vsix = null;
      ok((await api.update(true)) === "error" && /아직 올라오지/.test(last("upd").text), "업데이트: 설치 파일이 아직 없으면 그렇다고 알림");
      feed.ver = cur.version;
      ok((await api.update(true)) === "same" && last("upd").text === "최신 버전입니다" && ran.length === 0, "업데이트: 같은 버전이면 그대로");
      await stopExt();
      // 강사용: 공유 중에는 미룬다
      process.env.LIVE_CODE_EXT_ROLE = "instructor"; state.host = { pid: 1, port: 1, token: "t", root: share }; feed.ver = nextVer; feed.vsix = good();
      api = await fresh();
      ok((await api.update()) === "wait" && verNow() === cur.version && /공유를 멈추면/.test(last("upd").text) && ran.length === 0, "업데이트: 강사용은 공유 중이면 미룸");
      await stopExt(); delete process.env.LIVE_CODE_EXT_ROLE; state.host = null;
      // 학생용: 받아서 바꾸고 확장만 다시 띄운다
      api = await fresh();
      ok((await api.update()) === "updated" && verNow() === nextVer && fs.readFileSync(path.join(extDir, "extension.js"), "utf8").endsWith("// 새 버전\n") && fs.readFileSync(path.join(extDir, "media", "new.txt"), "utf8") === "새 파일"
        && !fs.existsSync(path.join(extDir, "[Content_Types].xml")) && fs.existsSync(path.join(extDir, "media", "panel.html")), "업데이트: 새 버전을 받아 설치된 자리의 파일을 바꿈");
      ok(ran.join() === "workbench.action.reloadWindow" && state.updated && state.updated.to === nextVer && state.updated.from === cur.version, "업데이트: 바꾼 뒤 이 확장만 다시 띄움");
      ok(!fs.readdirSync(extDir).some((f) => f.endsWith(".new")), "업데이트: 쓰다 만 파일을 남기지 않음");
      await stopExt();
      api = await fresh();                                   // 다시 뜬 뒤
      const st9 = await next("state", () => handler({ t: "ready" }));
      ok(st9.ver === nextVer && st9.note && /업데이트했습니다/.test(st9.note.text) && !state.updated, "업데이트: 다시 뜨면 한 번 알리고 새 버전을 보여 줌");
      ok((await api.update()) === "same", "업데이트: 다시 받지 않음");
      process.env.LIVE_CODE_EXT_UPDATE = "0"; const h0 = feed.hits;
      ok((await api.update(true)) === "off" && feed.hits === h0, "업데이트: 꺼 두면 묻지 않음");
    } finally { up.close(); delete process.env.LIVE_CODE_EXT_UPDATE_URL; process.env.LIVE_CODE_EXT_UPDATE = "0"; }
  } catch (e) { console.log("ERROR " + (e.stack || e.message) + "\n마지막 오류: " + JSON.stringify(last("error") || null)); failed++; }
  finally { for (const x of ctx.subscriptions) x.dispose(); if (ext) ext.deactivate();
    // Windows에서는 srv.kill()이 uv만 끝내고 그 아래 파이썬 서버가 남아 임시 폴더를 잡고 있다. 딸린 프로세스까지 끝낸다
    if (process.platform === "win32") require("node:child_process").spawnSync("taskkill", ["/pid", String(srv.pid), "/T", "/F"], { stdio: "ignore" }); else srv.kill();
    await sleep(300);
    try { fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch (e) { console.log("임시 폴더를 지우지 못했습니다: " + tmp); } }
  console.log(failed ? `실패 ${failed}개 (통과 ${passed}개)` : `모두 통과 (${passed}개)`); process.exit(failed ? 1 : 0);
})();
