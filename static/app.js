const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const fmtPct = x => (x >= 0 ? '+' : '') + (Math.abs(x) >= 100 ? Math.round(x).toLocaleString('en-US') : x.toFixed(1)) + '%';
let busy = false;
const PACE = Math.min(3000, +new URLSearchParams(location.search).get('pace') || 650);

function chip(label, sub, q, cls) {
  const b = document.createElement('button'); b.className = 'chip'; b.type = 'button';
  b.innerHTML = esc(label) + (sub ? ' <small class="' + (cls || '') + '">' + esc(sub) + '</small>' : '');
  b.onclick = () => { $('#q').value = q; run(q); };
  return b;
}

async function boot() {
  const p = await fetch('/api/presets').then(r => r.json());
  p.presets.forEach(t => $('#presets').appendChild(chip(t.symbol, t.name, t.symbol)));
  try {
    const m = await fetch('/api/movers').then(r => r.json());
    $('#movers').innerHTML = '';
    (m.movers || []).forEach(t => $('#movers').appendChild(chip(t.symbol, fmtPct(t.h24), t.mint, t.h24 >= 0 ? 'up' : 'down')));
    $('#movers-src').textContent = 'From ' + m.endpoint + ' · fetched ' + m.at.replace('T', ' ').replace('Z', ' UTC') + ' · pools with $20K+ reserve, ranked by |24h change|';
  } catch (e) { $('#movers').innerHTML = '<i class="muted">movers unavailable</i>'; }
  const h = decodeURIComponent(location.hash.slice(1));
  if (h) { $('#q').value = h; run(h); }
}

function spark(series, start) {
  if (!series || series.length < 3) return '';
  const W = 560, H = 64, xs = series.map(r => r[0]), ys = series.map(r => r[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const X = x => (x - x0) / (x1 - x0 || 1) * W, Y = y => H - 4 - (y - y0) / (y1 - y0 || 1) * (H - 8);
  const d = series.map((r, i) => (i ? 'L' : 'M') + X(r[0]).toFixed(1) + ' ' + Y(r[1]).toFixed(1)).join(' ');
  const sx = start ? X(start) : null;
  return '<div class="sparkw"><svg class="spark" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H + '">' +
    (sx !== null ? '<rect x="' + sx + '" y="0" width="' + (W - sx) + '" height="' + H + '" fill="rgba(255,159,67,.10)"/><line x1="' + sx + '" x2="' + sx + '" y1="0" y2="' + H + '" stroke="#ff9f43" stroke-dasharray="3 3"/>' : '') +
    '<path d="' + d + '" fill="none" stroke="#38d9f5" stroke-width="2"/></svg><div class="muted" style="font-family:var(--mono);font-size:11px">last 72 hourly closes · shaded = since the move started</div></div>';
}

function stepEl(s) {
  const li = document.createElement('li'); li.className = 'st run'; li.id = 'step-' + s.n;
  li.innerHTML = '<div class="st-h"><span class="n">S' + s.n + '</span><span>' + esc(s.title) + '</span><span class="tool">' + esc(s.tool) + '</span><span class="ok"></span></div>' +
    '<div class="ep"><b>' + (s.tool === 'Solana RPC' ? 'RPC' : 'GET') + '</b> ' + esc(s.endpoint) + ' · <span class="at">' + esc(s.at.replace('T', ' ').replace('Z', ' UTC')) + '</span> · ' + s.ms + ' ms</div>' +
    '<ul>' + s.lines.map(l => '<li>' + esc(l) + '</li>').join('') + '</ul>' + (s.data && s.data.series ? spark(s.data.series, s.data.start) : '');
  if (!s.ok) li.classList.add('bad');
  return li;
}

const cite = n => '<a class="cite" href="#step-' + n + '" data-n="' + n + '">S' + n + '</a>';
const line = ([t, n]) => esc(t) + cite(n);

function renderNote(n) {
  const up = (n.move || 0) >= 0;
  let h = '<div class="headline"><span class="big ' + (up ? 'up' : 'down') + '">' + esc(n.symbol) + ' ' + (n.move != null ? fmtPct(n.move) : '') + ' <span class="muted" style="font-size:15px;font-weight:500">24h</span></span>' + n.headline.map(line).join('<br>') + '</div>';
  h += '<div class="sec">Likely drivers, ranked by evidence</div>';
  h += n.drivers.map((d, i) => '<div class="drv s-' + d.strength + '"><div class="drv-h"><span class="rk">#' + (i + 1) + '</span>' + esc(d.label) + '<span class="pill">' + (d.strength === 'none' ? 'no driver' : d.strength + ' · ' + d.score) + '</span></div>' + d.ev.map(e => '<div class="ev">' + line(e) + '</div>').join('') + '</div>').join('');
  if (n.flags.length) h += '<div class="sec">Risk flags</div><ul class="flagl">' + n.flags.map(f => '<li>⚠ ' + line(f) + '</li>').join('') + '</ul>';
  if (n.ruled_out.length) h += '<div class="sec">Checked and ruled out</div><ul class="rul">' + n.ruled_out.map(r => '<li>' + line(r) + '</li>').join('') + '</ul>';
  h += '<div class="disc">Engine: ' + esc(n.engine) + ' · note generated ' + esc(n.generated_at.replace('T', ' ').replace('Z', ' UTC')) + '. Likely drivers, not certainty. No price predictions. Not financial advice. Data by CoinGecko API.</div>';
  $('#note').innerHTML = h;
  $('#note-meta').textContent = n.drivers.length + ' driver' + (n.drivers.length === 1 ? '' : 's') + ' · ' + n.ruled_out.length + ' ruled out';
}

document.addEventListener('click', e => {
  const c = e.target.closest('.cite'); if (!c) return;
  e.preventDefault();
  const el = document.getElementById('step-' + c.dataset.n); if (!el) return;
  document.querySelectorAll('.st.hl').forEach(x => x.classList.remove('hl'));
  el.classList.add('hl'); el.scrollIntoView({behavior: 'smooth', block: 'center'});
  setTimeout(() => el.classList.remove('hl'), 6500);
});

async function run(q) {
  q = (q || '').trim(); if (!q || busy) return;
  busy = true; $('#go').disabled = true; history.replaceState(null, '', '#' + encodeURIComponent(q));
  $('#out').classList.remove('hidden'); $('#trace').innerHTML = '';
  $('#note').innerHTML = '<div class="wait">The note appears when the agent finishes its checks.</div>'; $('#note-meta').textContent = '';
  $('#trace-meta').textContent = 'running…';
  const t0 = performance.now(); let nSteps = 0, last = performance.now();
  try {
    const r = await fetch('/api/run?q=' + encodeURIComponent(q));
    if (!r.ok) { const j = await r.json().catch(() => ({})); throw new Error(j.message || ('HTTP ' + r.status)); }
    const rd = r.body.getReader(), dec = new TextDecoder(); let buf = '';
    const handle = async ev => {
      if (ev.type === 'step') {
        const el = stepEl(ev); $('#trace').appendChild(el); nSteps++;
        const wait = Math.max(0, PACE - (performance.now() - last)); await sleep(wait);
        el.classList.remove('run'); el.querySelector('.ok').textContent = ev.ok ? '✓' : '–'; last = performance.now();
        $('#trace-meta').textContent = nSteps + ' tool calls…';
      } else if (ev.type === 'note') {
        await sleep(350); renderNote(ev);
        $('#trace-meta').textContent = nSteps + ' steps · ' + ((performance.now() - t0) / 1000).toFixed(1) + ' s';
      } else if (ev.type === 'error') {
        $('#note').innerHTML = '<div class="err">' + esc(ev.message) + '</div>';
        $('#trace-meta').textContent = 'stopped';
      }
    };
    for (;;) {
      const {value, done} = await rd.read(); if (done) break;
      buf += dec.decode(value, {stream: true});
      let i; while ((i = buf.indexOf('\n')) >= 0) { const ln = buf.slice(0, i); buf = buf.slice(i + 1); if (ln.trim()) await handle(JSON.parse(ln)); }
    }
    if (buf.trim()) await handle(JSON.parse(buf));
  } catch (e) {
    $('#note').innerHTML = '<div class="err">' + esc(e.message) + '</div>'; $('#trace-meta').textContent = 'failed';
  } finally { busy = false; $('#go').disabled = false; }
}

$('#f').addEventListener('submit', e => { e.preventDefault(); run($('#q').value); });
boot();
