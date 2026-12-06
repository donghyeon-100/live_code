// Live Code 웹 화면이 PlayLab 웹뷰 안에서 돌게 하는 코드. extension.js가 화면 맨 앞에 끼워 넣는다.
// 웹뷰는 바깥 주소로 나가지 못하므로 화면의 요청을 모두 확장(Node)으로 넘긴다.
(() => {
  const C = __LC_CFG__, vs = acquireVsCodeApi(), wait = new Map(), streams = new Map(), handlers = [];
  let seq = 0;
  const send = (m) => vs.postMessage(m);
  const ours = (u) => typeof u === 'string' && u.startsWith('/') && !u.startsWith('//');
  const bytes = (s) => Uint8Array.from(atob(s || ''), (c) => c.charCodeAt(0));
  const ask = (url, o = {}) => new Promise((res) => { const id = ++seq; wait.set(id, res); send({ t: 'req', id, url, method: o.method || 'GET', headers: o.headers || {}, body: typeof o.body === 'string' ? o.body : null }); });
  window.__lcx = { cfg: C, send, on: (f) => handlers.push(f) };

  // 주소: 화면은 서버 주소를 자기 주소로 안다(QR, 강사용 주소, 새로고침)
  window.__lcLoc = { origin: C.base, hostname: C.hostname, host: C.host, protocol: C.protocol, pathname: '/', search: '', href: C.base + '/',
    hash: C.admin ? '#admin=' + C.admin : '', reload() { send({ t: 'reload' }); } };

  // 저장값(localStorage): 확장이 대신 보관한다
  const mem = Object.assign({}, C.store);
  const ls = { getItem: (k) => (k in mem ? mem[k] : null), setItem(k, v) { v = String(v); if (mem[k] !== v) { mem[k] = v; send({ t: 'store', k, v }); } },
    removeItem(k) { if (k in mem) { delete mem[k]; send({ t: 'store', k, v: null }); } }, clear() {}, key: (i) => Object.keys(mem)[i] ?? null, get length() { return Object.keys(mem).length; } };
  try { Object.defineProperty(window, 'localStorage', { value: ls, configurable: true }); } catch (e) { /* 그대로 둔다 */ }
  if (!C.mine) delete mem.adm;                      // 강사 토큰은 내가 띄운 공유에서만 쓴다

  // fetch
  const real = window.fetch.bind(window);
  window.fetch = (u, o) => {
    u = typeof u === 'string' ? u : String((u && u.url) || u);
    if (!ours(u)) return real(u, o);
    return ask(u, o || {}).then((r) => {
      if (!r.status) throw new TypeError('Failed to fetch');
      return new Response([204, 304].includes(r.status) ? null : bytes(r.b64), { status: r.status, headers: { 'Content-Type': r.type || 'application/octet-stream' } });
    });
  };

  // EventSource. 다시 붙기는 확장이 한다
  window.EventSource = class {
    constructor(u) { this.id = ++seq; this.url = String(u); this.readyState = 0; this.onmessage = this.onerror = this.onopen = null; this.ls = {}; streams.set(this.id, this); send({ t: 'sse', id: this.id, url: this.url }); }
    close() { this.readyState = 2; streams.delete(this.id); send({ t: 'sseClose', id: this.id }); }
    addEventListener(t, f) { (this.ls[t] || (this.ls[t] = [])).push(f); }
    removeEventListener(t, f) { this.ls[t] = (this.ls[t] || []).filter((x) => x !== f); }
    fire(t, e) { const f = this['on' + t]; if (f) f.call(this, e); (this.ls[t] || []).forEach((x) => x.call(this, e)); }
  };

  addEventListener('message', (ev) => {
    const m = ev.data;
    if (!m || !m.t) return;
    if (m.t === 'res') { const f = wait.get(m.id); wait.delete(m.id); if (f) f(m); return; }
    const s = streams.get(m.id);
    if (m.t === 'sseOpen') { if (s) { s.readyState = 1; s.fire('open', new Event('open')); } return; }
    if (m.t === 'sseMsg') { if (s) s.fire('message', new MessageEvent('message', { data: m.data })); handlers.forEach((f) => f({ t: '_sse', data: m.data })); return; }
    if (m.t === 'sseErr') { if (s) { s.readyState = 0; s.fire('error', new Event('error')); } return; }
    handlers.forEach((f) => f(m));
  });

  // 그림·스크립트·스타일: 서버 안의 주소(/lib, /api/blob, /api/img)는 받아 와서 blob 주소로 바꾼다
  const cache = new Map();
  const blob = (u) => { if (!cache.has(u)) cache.set(u, ask(u).then((r) => { if (r.status !== 200) { cache.delete(u); throw new Error('load'); } return URL.createObjectURL(new Blob([bytes(r.b64)], { type: (r.type || '').split(';')[0] || 'application/octet-stream' })); })); return cache.get(u); };
  function patch(proto, prop, handle) {
    const d = Object.getOwnPropertyDescriptor(proto, prop);
    Object.defineProperty(proto, prop, { configurable: true, enumerable: d.enumerable,
      get() { return this.__lcu || d.get.call(this); },
      set(v) { if (ours(v)) { this.__lcu = v; handle(this, v, (x) => d.set.call(this, x)); } else { this.__lcu = null; d.set.call(this, v); } } });
  }
  const viaBlob = (el, u, set) => blob(u).then((x) => { if (el.__lcu === u) set(x); }, () => el.dispatchEvent(new Event('error')));
  patch(HTMLScriptElement.prototype, 'src', viaBlob);
  patch(HTMLImageElement.prototype, 'src', viaBlob);
  // 스타일은 blob으로 못 읽는다(CSP). 글로 받아 <style>로 넣는다
  patch(HTMLLinkElement.prototype, 'href', (el, u) => ask(u).then((r) => {
    if (r.status !== 200) return el.dispatchEvent(new Event('error'));
    const st = document.createElement('style'); st.textContent = new TextDecoder().decode(bytes(r.b64)); st.dataset.from = u; document.head.appendChild(st); el.dispatchEvent(new Event('load'));
  }));
  // innerHTML로 들어온 그림(노트북 출력 등)
  const imgSet = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src').set;
  const fix = (im) => { const u = im.getAttribute('src'); if (ours(u) && im.__lcu !== u) imgSet.call(im, u); };
  new MutationObserver((list) => { for (const r of list) { if (r.type === 'attributes') { if (r.target.tagName === 'IMG') fix(r.target); continue; }
    r.addedNodes.forEach((n) => { if (n.nodeType !== 1) return; if (n.tagName === 'IMG') fix(n); n.querySelectorAll && n.querySelectorAll('img[src^="/"]').forEach(fix); }); } })
    .observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ['src'] });

  // 링크: 바깥 주소는 브라우저로, 내려받기는 내 실습 폴더에 받기로
  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('a[href]');
    if (!a) return;
    const h = a.getAttribute('href') || '';
    if (h.startsWith('#')) return;
    e.preventDefault();
    if (/^https?:\/\//i.test(h)) send({ t: 'link', url: h });
    else if (h.startsWith('/api/raw?')) window.__lcx.save && window.__lcx.save(new URLSearchParams(h.split('?')[1]).get('path'), false);
    else if (h.startsWith('/api/zip')) window.__lcx.saveAll && window.__lcx.saveAll();
  }, true);
  window.open = (u) => { if (/^https?:\/\//i.test(String(u))) send({ t: 'link', url: String(u) }); return null; };

  // 복사
  try { Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: (t) => { send({ t: 'copy', text: String(t) }); return Promise.resolve(); } } }); } catch (e) { /* 화면의 대체 경로를 쓴다 */ }
  try { Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true }); } catch (e) { /* 그대로 */ }
  try { history.replaceState = () => {}; } catch (e) { /* 그대로 */ }
})();
