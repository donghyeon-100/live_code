// 확장이 스스로 새 버전으로 바꾼다.
// PlayLab(3.0.9)에는 확장 업데이트가 없다. 그래서 GitHub에 올려 둔 설치 파일(.vsix)을 받아
// 설치된 자리의 파일을 바꾸고, 확장만 다시 띄운다(extension.js가 한다).
//   버전 확인: 저장소 main의 playlab_extension/package.json
//   설치 파일: 릴리즈 playlab-v<버전> 의 live-code-viewer-<버전>.vsix / live-code-instructor-<버전>.vsix
// 받은 파일은 이름·버전·경로·CRC를 확인한 뒤에만 쓴다. 표준 모듈만 쓴다.
const https = require("node:https");
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");

const REPO = "donghyeon-100/live_code";
const HOSTS = /^(github\.com|raw\.githubusercontent\.com|[a-z0-9-]+\.githubusercontent\.com)$/;
const MAX_VSIX = 5_000_000, MAX_FILE = 5_000_000, MAX_ALL = 20_000_000;

// 시험·미리보기에서는 LIVE_CODE_EXT_UPDATE_URL로 받는 곳을 바꾼다(그 아래에 package.json과 vsix를 둔다)
function source() {
  const over = (process.env.LIVE_CODE_EXT_UPDATE_URL || "").replace(/\/+$/, "");
  if (over) return { test: true, version: over + "/package.json", vsix: (name, v) => `${over}/${name}-${v}.vsix` };
  return { test: false, version: `https://raw.githubusercontent.com/${REPO}/main/playlab_extension/package.json`,
    vsix: (name, v) => `https://github.com/${REPO}/releases/download/playlab-v${v}/${name}-${v}.vsix` };
}

function fetch(url, { max, test, hops = 5 }) {
  return new Promise((resolve, reject) => {
    let u;
    try { u = new URL(url); } catch (e) { return reject(new Error("주소가 올바르지 않습니다")); }
    if (!test && (u.protocol !== "https:" || !HOSTS.test(u.hostname))) return reject(new Error("GitHub이 아닌 곳에서는 받지 않습니다"));
    const req = (u.protocol === "https:" ? https : http).get(u, { timeout: 15000, headers: { "User-Agent": "live-code-extension" } }, (res) => {
      if ([301, 302, 303, 307, 308].includes(res.statusCode) && res.headers.location) {
        res.resume();
        if (hops <= 0) return reject(new Error("주소가 계속 바뀝니다"));
        return resolve(fetch(new URL(res.headers.location, u).href, { max, test, hops: hops - 1 }));
      }
      if (res.statusCode !== 200) { res.resume(); return reject(Object.assign(new Error("받지 못했습니다(" + res.statusCode + ")"), { status: res.statusCode })); }
      const chunks = []; let n = 0;
      res.on("data", (c) => { n += c.length; if (n > max) req.destroy(new Error("파일이 너무 큽니다")); else chunks.push(c); });
      res.on("end", () => resolve(Buffer.concat(chunks)));
    });
    req.on("timeout", () => req.destroy(new Error("GitHub이 응답하지 않습니다")));
    req.on("error", (e) => reject(new Error(e.code === "ENOTFOUND" || e.code === "EAI_AGAIN" ? "인터넷에 연결되어 있지 않습니다" : e.message)));
  });
}

const nums = (v) => String(v).split(".").map((x) => parseInt(x, 10) || 0);
function newer(a, b) {            // a가 b보다 새 버전인지
  const x = nums(a), y = nums(b);
  for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0);
  return false;
}

let table = null;
function crc32(buf) {
  if (!table) { table = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; table[n] = c >>> 0; } }
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = table[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

// vsix(zip)를 푼다. { "extension/…": Buffer } 를 돌려준다
function unzip(buf) {
  let e = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 22 - 65535); i--) if (buf.readUInt32LE(i) === 0x06054b50) { e = i; break; }
  if (e < 0) throw new Error("설치 파일이 깨졌습니다");
  const count = buf.readUInt16LE(e + 10); let p = buf.readUInt32LE(e + 16), all = 0;
  const out = {};
  for (let i = 0; i < count; i++) {
    if (p + 46 > buf.length || buf.readUInt32LE(p) !== 0x02014b50) throw new Error("설치 파일이 깨졌습니다");
    const method = buf.readUInt16LE(p + 10), crc = buf.readUInt32LE(p + 16), csize = buf.readUInt32LE(p + 20), size = buf.readUInt32LE(p + 24);
    const nlen = buf.readUInt16LE(p + 28), xlen = buf.readUInt16LE(p + 30), clen = buf.readUInt16LE(p + 32), at = buf.readUInt32LE(p + 42);
    const name = buf.toString("utf8", p + 46, p + 46 + nlen);
    p += 46 + nlen + xlen + clen;
    if (name.endsWith("/")) continue;
    if (size > MAX_FILE || (all += size) > MAX_ALL) throw new Error("설치 파일이 너무 큽니다");
    if (at + 30 > buf.length || buf.readUInt32LE(at) !== 0x04034b50) throw new Error("설치 파일이 깨졌습니다");
    const start = at + 30 + buf.readUInt16LE(at + 26) + buf.readUInt16LE(at + 28), raw = buf.subarray(start, start + csize);
    if (raw.length !== csize) throw new Error("설치 파일이 깨졌습니다");
    let data;
    if (method === 0) data = Buffer.from(raw);
    else if (method === 8) data = zlib.inflateRawSync(raw, { maxOutputLength: MAX_FILE });
    else throw new Error("풀 수 없는 설치 파일입니다");
    if (data.length !== size || crc32(data) !== crc) throw new Error("설치 파일이 깨졌습니다");
    out[name] = data;
  }
  return out;
}

// 푼 파일이 이 확장의 새 버전이 맞는지 보고, 쓸 파일 목록을 돌려준다([확장 폴더 기준 경로, 내용])
function vet(files, pkg, want) {
  const list = [];
  for (const [name, data] of Object.entries(files)) {
    if (!name.startsWith("extension/")) continue;            // [Content_Types].xml 같은 것은 쓰지 않는다
    const rel = name.slice("extension/".length);
    if (!rel || rel.includes("\\") || rel.includes(":") || path.posix.isAbsolute(rel) || rel.split("/").some((s) => s === ".." || s === "." || s === ""))
      throw new Error("설치 파일에 이상한 경로가 있습니다");
    list.push([rel, data]);
  }
  const pj = list.find(([rel]) => rel === "package.json");
  if (!pj || !list.some(([rel]) => rel === "extension.js")) throw new Error("확장 설치 파일이 아닙니다");
  let next;
  try { next = JSON.parse(pj[1].toString("utf8")); } catch (e) { throw new Error("확장 설치 파일이 아닙니다"); }
  if (next.name !== pkg.name || next.publisher !== pkg.publisher) throw new Error("다른 확장의 설치 파일입니다");
  if (next.version !== want || !newer(next.version, pkg.version)) throw new Error("설치 파일의 버전이 맞지 않습니다");
  return list;
}

// 설치된 자리의 파일을 바꾼다. package.json을 맨 끝에 써서, 중간에 멈추면 다음에 다시 하게 한다
function apply(dir, list) {
  const order = list.filter(([rel]) => rel !== "package.json").concat(list.filter(([rel]) => rel === "package.json"));
  const root = path.resolve(dir);
  for (const [rel, data] of order) {
    const to = path.resolve(root, ...rel.split("/"));
    if (to !== root && !to.startsWith(root + path.sep)) throw new Error("설치 파일에 이상한 경로가 있습니다");
    fs.mkdirSync(path.dirname(to), { recursive: true });
    const tmp = to + ".new";
    fs.writeFileSync(tmp, data);
    try { fs.renameSync(tmp, to); } catch (e) { fs.writeFileSync(to, data); try { fs.unlinkSync(tmp); } catch (e2) { /* 남아도 된다 */ } }   // Windows에서 바꿔치기가 막히면 덮어쓴다
  }
}

// 새 버전이 있는지 본다. { current, latest, newer }
async function look(pkg) {
  const src = source();
  const latest = String(JSON.parse((await fetch(src.version, { max: 100_000, test: src.test })).toString("utf8")).version || "");
  if (!/^\d+\.\d+\.\d+$/.test(latest)) throw new Error("버전을 알 수 없습니다");
  return { current: pkg.version, latest, newer: newer(latest, pkg.version) };
}

// 새 버전을 받아 설치된 자리에 쓴다
async function install(dir, pkg, version) {
  const src = source();
  let buf;
  try { buf = await fetch(src.vsix(pkg.name, version), { max: MAX_VSIX, test: src.test }); }
  catch (e) { if (e.status === 404) throw new Error(`${version} 설치 파일이 아직 올라오지 않았습니다`); throw e; }
  apply(dir, vet(unzip(buf), pkg, version));
}

module.exports = { look, install, newer, unzip, vet, crc32, enabled: () => process.env.LIVE_CODE_EXT_UPDATE !== "0" };
