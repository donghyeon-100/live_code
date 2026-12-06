// 화면(media/view.html)을 PlayLab 없이 브라우저에서 본다. 확장(extension.js)은 가짜 vscode로 이 프로세스에서 돈다.
//   node playlab_extension/dev_preview.js <작업 폴더> [미리보기 포트, 기본 8151]
//   강사용으로 보려면 앞에 LIVE_CODE_EXT_ROLE=instructor 를 붙인다
// PlayLab에서 "확장 다시 시작"을 누르면 다른 확장까지 다시 뜨므로, 화면을 고칠 때는 먼저 이것으로 본다.
// 실제 PlayLab과 다른 점: 색(테마 변수)이 없고, 편집기에 열기·클립보드·브라우저로 열기는 콘솔에 찍기만 한다.
const Module = require("node:module"), path = require("node:path"), fs = require("node:fs"), http = require("node:http");
const ws = path.resolve(process.argv[2] || "."), port = +process.argv[3] || 8151, here = __dirname;
const queue = [], waiting = [], state = {}; let handler = () => {}, html = "", ver = 0;
const flush = () => { while (waiting.length && queue.length) waiting.shift().end(JSON.stringify(queue.splice(0))); };
const view = { webview: { options: {}, asWebviewUri: (u) => "/media/" + path.basename(u.fsPath), onDidReceiveMessage: (f) => (handler = f), postMessage: (m) => { queue.push(m); flush(); }, set html(v) { html = v; ver++; queue.length = 0; queue.push({ t: "__reload", v: ver }); flush(); } } };
const log = (what) => async (x) => console.log(what, String(x && x.fsPath ? x.fsPath : x).slice(0, 200));
const vscode = { Uri: { file: (p) => ({ fsPath: p }), parse: (u) => u }, workspace: { workspaceFolders: [{ uri: { fsPath: ws } }] },
  env: { clipboard: { writeText: log("[복사]") }, openExternal: log("[브라우저로 열기]") },
  window: { registerWebviewViewProvider: (id, p) => (p.resolveWebviewView(view), { dispose() {} }), showTextDocument: log("[편집기에 열기]") } };
const load = Module._load; Module._load = function (r, ...a) { return r === "vscode" ? vscode : load.call(this, r, ...a); };
const ctx = { subscriptions: [], extensionPath: here, globalState: { get: (k, d) => state[k] ?? d, update: async (k, v) => { state[k] = v; } } };
const ext = require(path.join(here, "extension.js")); ext.activate(ctx);
const SHIM = `<script>let _s=null;const __f=window.fetch.bind(window);function acquireVsCodeApi(){return{postMessage:m=>__f('/m',{method:'POST',body:JSON.stringify(m)}),getState:()=>_s,setState:s=>{_s=s}}}
(async function poll(){for(;;){try{for(const m of await (await __f('/poll')).json()){if(m.t==='__reload'){if(m.v!==__V__)return location.reload();continue}dispatchEvent(new MessageEvent('message',{data:m}))}}catch(e){await new Promise(r=>setTimeout(r,500))}}})();</script>`;
// PlayLab 웹뷰의 CSP를 그대로 옮긴 것(확장 주소 자리에 'self'). 화면이 서버로 직접 나가면 여기서도 막힌다
const CSP = "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval' 'self' blob:; style-src 'unsafe-inline' 'self' https://fonts.googleapis.com; font-src 'self' data: https://fonts.gstatic.com; img-src 'self' data: blob: https:; media-src 'self' data: blob:; connect-src 'self' data: blob:; worker-src 'self' blob:; frame-src 'self'";
const TYPES = { ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml" };
http.createServer((req, res) => {
  if (req.url === "/") { res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": CSP, "Cache-Control": "no-store" }); return res.end(html.replace("<head>", () => "<head>" + SHIM.replace("__V__", ver))); }
  if (req.url.startsWith("/media/")) { const f = path.join(here, "media", path.basename(req.url)); if (!fs.existsSync(f)) { res.writeHead(404); return res.end(); } res.writeHead(200, { "Content-Type": TYPES[path.extname(f)] || "application/octet-stream" }); return res.end(fs.readFileSync(f)); }
  if (req.url === "/m" && req.method === "POST") { let b = ""; req.on("data", (c) => (b += c)); return req.on("end", () => { res.end("{}"); try { handler(JSON.parse(b)); } catch (e) { console.log(e); } }); }
  if (req.url === "/poll") { res.writeHead(200, { "Content-Type": "application/json" }); waiting.push(res); req.on("close", () => { const i = waiting.indexOf(res); if (i >= 0) waiting.splice(i, 1); }); setTimeout(() => { const i = waiting.indexOf(res); if (i >= 0) { waiting.splice(i, 1); res.end("[]"); } }, 20000); return flush(); }
  res.writeHead(404); res.end();
}).listen(port, "127.0.0.1", () => console.log(`미리보기: http://127.0.0.1:${port}/   작업 폴더: ${ws}`));
const bye = () => { ext.deactivate(); process.exit(0); };
process.on("SIGINT", bye); process.on("SIGTERM", bye);
