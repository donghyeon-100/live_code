// 확장(extension.js)의 Node 쪽 시험. PlayLab 없이 가짜 vscode로 돌린다.
//   node playlab_extension/test_extension.js      (uv가 있어야 한다. 시험용 서버를 직접 띄우고 끈다)
// 화면이 실제로 그려지는지는 여기서 보지 않는다. dev_preview.js로 브라우저에서 본다.
const Module = require("node:module"), path = require("node:path"), fs = require("node:fs"), os = require("node:os");
const { spawn } = require("node:child_process"), http = require("node:http"), net = require("node:net");

const here = __dirname, tmp = fs.mkdtempSync(path.join(os.tmpdir(), "lc-ext-"));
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

const sent = [], state = {}, shown = [], clip = [], opened = [], htmls = []; let handler;
const view = { webview: { options: {}, asWebviewUri: (u) => "X:" + u.fsPath, onDidReceiveMessage: (f) => (handler = f), postMessage: (m) => sent.push(m), set html(v) { htmls.push(v); }, get html() { return htmls[htmls.length - 1]; } } };
const vscode = { Uri: { file: (p) => ({ fsPath: p }), parse: (u) => u }, workspace: { workspaceFolders: [{ uri: { fsPath: ws } }] },
  env: { clipboard: { writeText: async (t) => clip.push(t) }, openExternal: async (u) => opened.push(String(u)) },
  window: { registerWebviewViewProvider: (id, p) => (p.resolveWebviewView(view), { dispose() {} }), showTextDocument: async (u) => shown.push(u.fsPath) } };
const load = Module._load; Module._load = function (r, ...a) { return r === "vscode" ? vscode : load.call(this, r, ...a); };
const newCtx = () => ({ subscriptions: [], extensionPath: here, globalState: { get: (k, d) => state[k] ?? d, update: async (k, v) => (state[k] = v) } });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, what, ms = 8000) { const end = Date.now() + ms; for (;;) { const v = fn(); if (v) return v; if (Date.now() > end) throw new Error("기다리다 끝남: " + what); await sleep(50); } }
const last = (t) => sent.filter((m) => m.t === t).pop();
const count = (t) => sent.filter((m) => m.t === t).length;
async function next(t, run) { const n = count(t); await run(); return until(() => count(t) > n && last(t), t); }
let failed = 0, passed = 0, rid = 0;
const ok = (c, name) => { console.log((c ? "PASS " : "FAIL ") + name); if (c) passed++; else failed++; };
const freePort = () => new Promise((res) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => res(p)); }); });
const status = (port) => new Promise((res) => http.get(`http://127.0.0.1:${port}/api/status`, (r) => { let b = ""; r.on("data", (c) => (b += c)); r.on("end", () => { try { res(JSON.parse(b)); } catch (e) { res(null); } }); }).on("error", () => res(null)));
// 화면이 하는 것처럼 확장을 거쳐 서버에 묻는다
async function req(url, o = {}) { const id = ++rid; await handler({ t: "req", id, url, ...o }); const r = await until(() => sent.find((m) => m.t === "res" && m.id === id), "res " + url); return { ...r, text: r.b64 ? Buffer.from(r.b64, "base64").toString("utf8") : "" }; }
const isPage = (h) => h.includes("__lcx") && h.includes('id="lcx"');
const isShell = (h) => h.includes('id="hstart"') && !h.includes("__lcx");

(async () => {
  const port = await freePort();
  const srv = spawn("uv", ["run", "--no-project", path.join(here, "..", "live_code.py"), share, "--port", String(port), "--data-dir", data],
    { env: { ...process.env, LIVE_CODE_ADMIN: "tok", PYTHONIOENCODING: "utf-8" }, stdio: "ignore" });
  let ctx = newCtx(), ext;
  try {
    await until(() => false, "", 1).catch(() => {});
    for (let i = 0; ; i++) { if (await status(port)) break; if (i > 150) throw new Error("시험용 서버가 뜨지 않음"); await sleep(100); }

    // ── 학생용 ──
    ext = require(path.join(here, "extension.js")); ext.activate(ctx);
    await until(() => htmls.length >= 2, "처음 화면"); ok(isShell(view.webview.html), "처음에는 주소 넣는 화면");
    const hello = await next("hello", () => handler({ t: "ready" })); ok(hello.folder === ws && hello.instructor === false, "실습 폴더 전달, 학생용");
    ok((await next("host", () => handler({ t: "host" }))).none === true, "학생용에는 공유 켜고 끄기가 없음");
    const n0 = htmls.length; await handler({ t: "hostStart", port: 1, dir: "" }); await sleep(300); ok(htmls.length === n0 && !state.host, "학생용은 공유 시작을 받지 않음");
    const bad = await next("error", () => handler({ t: "connect", url: "127.0.0.1:1" })); ok(bad.for === "connect" && !state.server, "없는 주소는 연결하지 않고 알림: " + bad.message);

    await handler({ t: "connect", url: `127.0.0.1:${port}/#admin=abc` });
    const page = view.webview.html;
    ok(isPage(page) && state.server === `http://127.0.0.1:${port}`, "연결하면 웹 화면을 띄우고 주소를 기억");
    ok(!/(src|href)="\/lib\//.test(page) && page.includes("hljs") && /<style id="hl-light">/.test(page), "처음부터 있는 라이브러리는 안에 넣음");
    ok(!/(?<![\w.$])location\./.test(page.replace(/__lcLoc\./g, "")) && page.includes("__lcLoc.hash"), "주소(location)는 서버 주소로 바꿔 넣음");
    const cfg = JSON.parse(/const C = (\{.*?\}), vs = /.exec(page)[1]);
    ok(cfg.base === state.server && cfg.mine === false && cfg.admin === "" && cfg.folder === true, "화면 설정: 서버 주소, 강사 토큰 없음");
    ok(page.indexOf("__lcx") < page.indexOf("const store="), "통신을 가로채는 코드가 웹 화면 코드보다 먼저 옴");

    const stt = await req("/api/state"); ok(stt.status === 200 && JSON.parse(stt.text).files.length === 3, "요청 전달: 파일 목록");
    ok((await req("/api/raw?path=" + encodeURIComponent(".env"))).status === 404, "요청 전달: 공유에서 빠지는 파일은 404");
    for (const u of ["http://127.0.0.1:" + port + "/api/state", "//example.com/x", "api/state"]) ok((await req(u)).status === 0, "서버 밖 주소는 넘기지 않음: " + u);
    ok((await req("/api/msg", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind: "text", text: "x" }) })).status === 403, "강사 토큰 없이는 팝업을 못 보냄");
    ok((await req("/api/msg", { method: "POST", headers: { "X-Admin": "tok", "Content-Type": "application/json" }, body: JSON.stringify({ kind: "code", text: "print(1)", lang: "python" }) })).status === 200, "강사 토큰이 있으면 보냄(머리말 전달)");
    ok(JSON.parse((await req("/api/msgs")).text).msgs[0].text === "print(1)", "팝업 메시지를 받음");
    const nb = JSON.parse((await req("/api/doc?path=nb.ipynb")).text), img = nb.cells[0].o[0];
    const bl = await req("/api/blob?h=" + img.h + "&path=nb.ipynb"); ok(bl.status === 200 && /^image\/png/.test(bl.type) && bl.b64.length > 50, "노트북 그림 출력을 받아 옴");
    if (fs.existsSync(path.join(data, "lib", "KaTeX"))) { const css = await req("/lib/KaTeX/0.16.9/katex.min.css"); ok(css.status === 200 && css.text.includes("data:font/woff2;base64,") && !/url\(fonts\/[\w-]+\.woff2\)/.test(css.text), "수식 글꼴을 CSS 안에 넣음"); }

    await handler({ t: "sse", id: 901, url: "/events?c=t1&n=" + encodeURIComponent("시험") });
    await until(() => sent.some((m) => m.t === "sseOpen" && m.id === 901), "sseOpen"); ok(true, "실시간 알림 연결");
    const init = JSON.parse((await until(() => sent.find((m) => m.t === "sseMsg" && m.id === 901), "첫 알림")).data); ok("v" in init || init.init, "첫 알림을 받음");
    fs.writeFileSync(path.join(share, "src/app.py"), "a = 1\nb = 22\nc = 3\n");
    await until(() => sent.some((m) => m.t === "sseMsg" && m.id === 901 && (JSON.parse(m.data).changed || []).some((c) => c[0] === "src/app.py")), "저장 알림"); ok(true, "강사가 저장하면 알림이 옴");
    ok(JSON.stringify(JSON.parse((await req("/api/doc?path=src/app.py")).text).chg) === "[[2,3]]", "바뀐 줄 정보");
    await handler({ t: "sseClose", id: 901 }); const nMsg = count("sseMsg");
    fs.writeFileSync(path.join(share, "note.md"), "# 메모 2\n"); await sleep(1200); ok(count("sseMsg") === nMsg, "닫은 알림은 더 오지 않음");

    // 저장값(화면의 localStorage 대신)
    await handler({ t: "store", k: "fs", v: "17" }); await handler({ t: "store", k: "name", v: "김학생" }); await handler({ t: "store", k: "fs", v: "18" }); await handler({ t: "store", k: "gone", v: "1" }); await handler({ t: "store", k: "gone", v: null });
    ok(state.store.fs === "18" && state.store.name === "김학생" && !("gone" in state.store), "저장값을 확장이 보관");
    await handler({ t: "reload" }); ok(JSON.parse(/const C = (\{.*?\}), vs = /.exec(view.webview.html)[1]).store.fs === "18", "다시 그리면 저장값이 화면에 들어감");

    // 받기
    ok((await next("local", () => handler({ t: "local", path: "src/app.py" }))).local === "none", "내 폴더에 없음");
    let s = await next("saved", () => handler({ t: "save", path: "src/app.py", show: true }));
    ok(s.was === "none" && !s.backup && fs.readFileSync(path.join(ws, "src/app.py"), "utf8") === "a = 1\nb = 22\nc = 3\n" && shown.length === 1, "새 파일로 받고 편집기에 엶");
    ok((await next("saved", () => handler({ t: "save", path: "src/app.py" }))).was === "same", "같은 내용이면 건드리지 않음");
    fs.writeFileSync(path.join(ws, "src/app.py"), "내가 고친 내용\n");
    ok((await next("local", () => handler({ t: "local", path: "src/app.py" }))).local === "diff", "내가 고치면 내 파일과 다름");
    s = await next("saved", () => handler({ t: "save", path: "src/app.py" }));
    ok(s.was === "diff" && fs.readFileSync(path.join(ws, s.backup), "utf8") === "내가 고친 내용\n" && fs.readFileSync(path.join(ws, "src/app.py"), "utf8") === "a = 1\nb = 22\nc = 3\n", "다르면 백업 뒤 덮어씀");
    for (const p of ["../evil.py", "/etc/x", "src/../../evil.py", "src\\..\\x.py", ".live_code_backup/x.py", ".env"]) { const e = await next("error", () => handler({ t: "save", path: p })); ok(e.for === "save", "거절: " + p + " → " + e.message); }
    ok(!fs.existsSync(path.join(tmp, "evil.py")) && !fs.existsSync(path.join(ws, ".env")), "폴더 밖에 쓰지 않고 빠지는 파일도 받지 않음");
    fs.writeFileSync(path.join(ws, "note.md"), "내 메모\n");
    const all = await next("savedAll", () => handler({ t: "saveAll" }));
    ok(all.n.none === 1 && all.n.diff === 1 && all.n.same === 1 && all.n.fail === 0 && fs.existsSync(path.join(ws, all.backup, "note.md")) && fs.existsSync(path.join(ws, "nb.ipynb")), "전체 받기: 새로 1, 덮어씀 1, 그대로 1");
    await next("copied", () => handler({ t: "copy", text: "print(1)", id: 1 })); ok(clip[0] === "print(1)", "복사");
    await handler({ t: "link", url: "https://example.com/a" }); await handler({ t: "link", url: "file:///etc/passwd" }); await handler({ t: "link", url: "javascript:alert(1)" });
    ok(opened.length === 1 && opened[0] === "https://example.com/a", "http 주소만 브라우저로 넘김");

    await handler({ t: "disconnect" }); ok(isShell(view.webview.html) && state.server === "" && state.lastServer === `http://127.0.0.1:${port}`, "연결 끊기: 주소 넣는 화면으로, 주소는 기억");
    ok((await next("hello", () => handler({ t: "ready" }))).server === state.lastServer, "지난 주소를 칸에 채워 줌");
    for (const x of ctx.subscriptions) x.dispose();

    // ── 강사용 ──
    process.env.LIVE_CODE_EXT_ROLE = "instructor"; process.env.LIVE_CODE_EXT_DATA = data;
    ctx = newCtx(); ext.activate(ctx); await sleep(200);
    fs.mkdirSync(path.join(ws, "02_shared", "day1"), { recursive: true }); fs.mkdirSync(path.join(ws, "01_lecture")); fs.mkdirSync(path.join(ws, ".git"));
    fs.writeFileSync(path.join(ws, "02_shared", "day1", "a.py"), "x = 1\n"); fs.writeFileSync(path.join(ws, "01_lecture", "secret.md"), "강사만\n");
    ok((await next("hello", () => handler({ t: "ready" }))).instructor === true, "강사용");
    const off = await until(() => last("host") && !last("host").none && last("host"), "host");
    ok(off.on === false && off.folder === ws && off.dirs.includes("02_shared") && off.dirs.includes("02_shared/day1") && off.dirs.includes("01_lecture") && !off.dirs.includes(".git") && !off.dirs.some((d) => d.startsWith(".live_code_backup")), "강사: 꺼져 있고 공유할 폴더 후보가 옴");
    for (const b of [undefined, "../share", "nope"]) { const e = await next("error", () => handler({ t: "hostStart", port: 1, dir: b })); ok(e.for === "hostStart", "강사: 거절 " + b + " → " + e.message); }
    const hp = await freePort();
    await handler({ t: "hostStart", port: hp, dir: "02_shared" });
    const hpage = view.webview.html, hcfg = JSON.parse(/const C = (\{.*?\}), vs = /.exec(hpage)[1]);
    ok(isPage(hpage) && state.host.pid > 0 && state.server === "http://127.0.0.1:" + hp && state.hostPort === hp, "강사: 공유를 시작하면 내 공유를 웹 화면으로 엶");
    ok(hcfg.mine === true && hcfg.admin === state.host.token && hcfg.admin.length >= 20, "강사: 화면이 강사 화면으로 열림(강사 토큰 전달)");
    ok((await status(hp)).root === "02_shared" && state["hostDir:" + ws] === "02_shared", "강사: 고른 폴더만 공유됨");
    const fl = JSON.parse((await req("/api/state")).text).files.map((f) => f[0]); ok(fl.length === 1 && fl[0] === "day1/a.py", "강사: 고르지 않은 폴더(01_lecture)는 보이지 않음");
    ok((await req("/api/admin", { headers: { "X-Admin": hcfg.admin } })).text === '{"ok":true}' && (await req("/api/admin", { headers: { "X-Admin": "tok" } })).text === '{"ok":false}', "강사: 내 토큰만 강사로 인정");
    ok((await req("/api/pause", { method: "POST", headers: { "X-Admin": hcfg.admin, "Content-Type": "application/json" }, body: '{"on":true}' })).status === 200 && (await status(hp)).paused === true, "강사: 화면에서 일시정지");
    const se = await next("error", () => handler({ t: "save", path: "day1/a.py" })); ok(/받을 필요/.test(se.message) && !fs.existsSync(path.join(ws, "day1")), "강사: 내가 공유하는 파일은 내 폴더에 다시 받지 않음");
    const pid = state.host.pid, nh = htmls.length;
    await handler({ t: "hostStart", port: hp, dir: "02_shared" }); ok(state.host.pid === pid && htmls.length === nh, "강사: 공유 화면에서는 또 시작하지 않음");
    await handler({ t: "hostStop" });
    ok(isShell(view.webview.html) && state.host === null && state.server === "", "강사: 공유 중지 → 주소 넣는 화면으로");
    ok((await next("hello", () => handler({ t: "ready" }))).note.text === "공유를 멈췄습니다", "강사: 멈췄다고 알림");
    await until(() => { try { process.kill(pid, 0); return false; } catch (e) { return true; } }, "서버 프로세스 끝남");
    ok((await status(hp)) === null, "강사: 중지하면 서버 프로세스가 끝나고 주소가 닫힘");
    ok((await status(port)) !== null, "강사: 다른 Live Code 서버는 건드리지 않음");
    // 쓰는 중인 포트(시험용 서버의 포트)로 시작하면 다음 번호에서 열린다
    await handler({ t: "hostStart", port, dir: "02_shared" });
    ok(state.host && state.host.port > port && state.host.port < port + 10, "강사: 포트가 쓰는 중이면 다음 번호로 엶 (" + (state.host && state.host.port) + ")");
    // 다른 사람 서버의 화면을 보고 있을 때는 그 화면이 내 공유를 건드리지 못한다
    const mine = state.host.pid;
    await handler({ t: "hostStop" }); await sleep(300);
    await handler({ t: "connect", url: `127.0.0.1:${port}` }); const nh2 = htmls.length;
    await handler({ t: "hostStart", port: hp, dir: "" }); await handler({ t: "hostOpen" }); await sleep(400);
    ok(htmls.length === nh2 && !state.host && opened.length === 1, "강사: 다른 서버의 화면에서 온 공유 시작은 받지 않음");
    void mine;
  } catch (e) { console.log("ERROR " + (e.stack || e.message) + "\n마지막 오류: " + JSON.stringify(last("error") || null)); failed++; }
  finally { for (const x of ctx.subscriptions) x.dispose(); if (ext) ext.deactivate(); srv.kill(); await sleep(300); fs.rmSync(tmp, { recursive: true, force: true }); }
  console.log(failed ? `실패 ${failed}개 (통과 ${passed}개)` : `모두 통과 (${passed}개)`); process.exit(failed ? 1 : 0);
})();
