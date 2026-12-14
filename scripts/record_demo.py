"""Record the demo video -> media/why-did-it-move-demo.mp4 (1920x1080, H.264 yuv420p, 30 fps, no audio).
Chrome DevTools screencast frames with real timestamps; ffmpeg builds the video. Also writes media/src/scenes.json
with the text that was on screen (trace steps and notes), so post and submission numbers match the video.
usage: python scripts/record_demo.py [base_url]
"""
import asyncio, base64, json, subprocess, sys, time
from pathlib import Path
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://why-did-it-move-alpha.vercel.app"
LIVE = "why-did-it-move-alpha.vercel.app"
REPO = "github.com/flokiweb3/why-did-it-move"
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "media" / "raw"; SRC = ROOT / "media" / "src"
RAW.mkdir(parents=True, exist_ok=True); SRC.mkdir(parents=True, exist_ok=True)
OUT = ROOT / "media" / "why-did-it-move-demo.mp4"
ZOOM = "1.18"
PACE = 1150

CURSOR_JS = """
document.addEventListener('DOMContentLoaded', () => {
  if (document.getElementById('__cur')) return;
  const c = document.createElement('div'); c.id='__cur';
  Object.assign(c.style,{position:'fixed',left:'0',top:'0',width:'22px',height:'22px',margin:'-11px 0 0 -11px',
    borderRadius:'50%',border:'2px solid rgba(233,238,245,.9)',background:'rgba(56,217,245,.22)',
    boxShadow:'0 0 0 6px rgba(56,217,245,.08)',pointerEvents:'none',zIndex:99999,opacity:'0'});
  document.documentElement.appendChild(c);
  addEventListener('mousemove', e => { c.style.opacity='1'; c.style.transform='translate('+e.clientX+'px,'+e.clientY+'px)'; }, true);
});
"""
CARD_JS = """
([html, show]) => {
  let o = document.getElementById('__card');
  if (!o) { o = document.createElement('div'); o.id='__card';
    Object.assign(o.style,{position:'fixed',inset:'0',zIndex:99998,display:'flex',alignItems:'center',justifyContent:'center',
      background:'radial-gradient(900px 500px at 70% 10%,rgba(56,217,245,.14),transparent 60%),#07090cf7',transition:'opacity .6s',opacity:'0',
      fontFamily:'Inter,system-ui',color:'#e9eef5',textAlign:'center'});
    document.documentElement.appendChild(o); }
  if (html !== null) o.innerHTML = html;
  o.style.pointerEvents = show ? 'auto' : 'none';
  requestAnimationFrame(() => o.style.opacity = show ? '1' : '0');
}
"""
SCROLL_JS = """
async ([sel, offset, ms]) => {
  const el = typeof sel === 'number' ? null : document.querySelector(sel);
  const z = parseFloat(getComputedStyle(document.body).zoom || '1') || 1;
  const start = scrollY;
  let target = el ? (start + el.getBoundingClientRect().top * 1 - offset) : sel;
  target = Math.max(0, Math.min(target, document.documentElement.scrollHeight - innerHeight));
  const t0 = performance.now();
  const ease = t => t < .5 ? 4*t*t*t : 1 - Math.pow(-2*t+2, 3)/2;
  await new Promise(res => { const step = now => { const t = Math.min(1,(now-t0)/ms);
    scrollTo(0, start + (target-start)*ease(t)); t < 1 ? requestAnimationFrame(step) : res(); }; requestAnimationFrame(step); });
}
"""
HIDE = "html{scrollbar-width:none}::-webkit-scrollbar{display:none}"
SCENES = {}

def card(title, sub="", foot=""):
    return ('<div style="max-width:1300px;padding:40px">'
            '<div style="font-family:JetBrains Mono,monospace;letter-spacing:.14em;color:#38d9f5;font-size:22px;margin-bottom:26px">WHY DID IT MOVE?</div>'
            f'<div style="font-size:64px;font-weight:800;line-height:1.12;letter-spacing:-.02em">{title}</div>'
            f'<div style="font-size:28px;color:#9fabbb;margin-top:28px;line-height:1.5">{sub}</div>'
            f'<div style="font-family:JetBrains Mono,monospace;font-size:24px;color:#ff9f43;margin-top:40px;line-height:1.7">{foot}</div></div>')

async def rect(page, sel, nth=0):
    return await page.evaluate("""([s,n]) => { const e=document.querySelectorAll(s)[n]; if(!e) return null;
      e.scrollIntoViewIfNeeded && 0; const r=e.getBoundingClientRect(); const z=parseFloat(getComputedStyle(document.body).zoom||'1')||1;
      return [r.left,r.top,r.width,r.height]; }""", [sel, nth])

async def hover(page, sel, nth=0, steps=30, fx=.5, fy=.5):
    r = await rect(page, sel, nth)
    if r: await page.mouse.move(r[0] + r[2]*fx, r[1] + r[3]*fy, steps=steps)
    return r

async def click(page, sel, nth=0, steps=28):
    await hover(page, sel, nth, steps); await page.wait_for_timeout(260)
    await page.mouse.down(); await page.wait_for_timeout(70); await page.mouse.up()

async def scroll(page, sel, offset=110, ms=1200):
    await page.evaluate(SCROLL_JS, [sel, offset, ms])

async def snap(page, label):
    SCENES[label] = await page.evaluate("""() => { const T = e => (e && e.innerText || '').replace(/\\s+/g,' ').trim();
      return {url: location.href, steps: [...document.querySelectorAll('.st')].map(T), note: T(document.querySelector('#note')),
              movers: T(document.querySelector('#movers')), movers_src: T(document.querySelector('#movers-src'))}; }""")
    (SRC / "scenes.json").write_text(json.dumps(SCENES, indent=1))

class Rec:
    def __init__(self, page): self.page = page
    async def start(self):
        self.frames = []
        self.cdp = await self.page.context.new_cdp_session(self.page)
        def on(p):
            self.frames.append((p["metadata"]["timestamp"], p["data"]))
            asyncio.ensure_future(self.cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}))
        self.cdp.on("Page.screencastFrame", on)
        self.t0 = time.time()
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 95, "maxWidth": 1920, "maxHeight": 1080, "everyNthFrame": 1})
    async def stop(self):
        t1 = time.time()
        await self.cdp.send("Page.stopScreencast"); await asyncio.sleep(0.2)
        d = RAW / "demo"; d.mkdir(exist_ok=True)
        for f in d.glob("*.jpg"): f.unlink()
        fr = sorted(self.frames); lines = ["ffconcat version 1.0"]
        for i, (ts, data) in enumerate(fr):
            p = d / f"{i:05d}.jpg"; p.write_bytes(base64.b64decode(data))
            nxt = fr[i + 1][0] if i + 1 < len(fr) else t1
            start = max(ts, self.t0) if i == 0 else ts
            lines += [f"file '{p.name}'", f"duration {max(0.001, nxt - start):.4f}"]
        lines.append(f"file '{(len(fr)-1):05d}.jpg'")
        (d / "list.ffconcat").write_text("\n".join(lines) + "\n")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(d / "list.ffconcat"),
                        "-vf", "fps=30,scale=1920:1080:flags=lanczos:in_range=pc:out_range=tv,format=yuv420p", "-c:v", "libx264", "-crf", "16", "-preset", "medium",
                        "-an", "-movflags", "+faststart", "-t", f"{t1 - self.t0:.3f}", str(OUT)], check=True)
        print(f"{len(fr)} frames over {t1 - self.t0:.1f}s -> {OUT}", flush=True)

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        ctx = await b.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        await ctx.add_init_script(CURSOR_JS)
        page = await ctx.new_page(); r = Rec(page)
        # pick the riskier token: today's biggest mover, and warm the server cache for both runs
        await page.goto(BASE + "/"); await page.wait_for_selector("#movers .chip", timeout=90000)
        mv = await page.evaluate("fetch('/api/movers').then(r=>r.json())")
        risky = mv["movers"][0]
        SCENES["movers_api"] = mv
        for q in ("JUP", risky["mint"]):
            await page.evaluate("q => fetch('/api/run?q='+encodeURIComponent(q)).then(r=>r.text())", q)
        await page.goto(BASE + "/?pace=" + str(PACE)); await page.wait_for_selector("#movers .chip", timeout=90000)
        await page.add_style_tag(content=HIDE + "body{zoom:" + ZOOM + "}")
        await page.mouse.move(1700, 900); await page.wait_for_timeout(600)
        await page.evaluate(CARD_JS, [card("A Solana token just moved 40%.<br>Why?",
            "Was it the whole narrative? One big wallet? A new pool? A volume spike on thin liquidity?<br>Usually you find out by opening ten tabs.",
            "An agent that checks it for you, and cites every number."), True])
        await page.wait_for_timeout(700)
        await r.start()
        await page.wait_for_timeout(6500)
        await page.evaluate(CARD_JS, [None, False]); await page.wait_for_timeout(900)
        # home: presets + movers
        await hover(page, "#presets .chip", 0, steps=30); await page.wait_for_timeout(700)
        await hover(page, "#movers .chip", 0, steps=26); await page.wait_for_timeout(900)
        await hover(page, "#movers .chip", 3, steps=26); await page.wait_for_timeout(900)
        await hover(page, "#movers-src", 0, steps=20, fx=.2); await page.wait_for_timeout(1500)
        # run JUP by typing
        await click(page, "#q"); await page.wait_for_timeout(300)
        await page.keyboard.type("JUP", delay=170); await page.wait_for_timeout(600)
        await click(page, "#go")
        await page.wait_for_selector("#step-1", timeout=60000)
        for n in range(1, 8):
            await page.wait_for_selector(f"#step-{n}:not(.run)", timeout=60000)
            if n in (3, 5):
                await scroll(page, f"#step-{n}", 120, 900)
            await hover(page, f"#step-{n} li", 0, steps=14, fx=.3)
        await page.wait_for_selector(".drv", timeout=60000); await page.wait_for_timeout(500)
        await snap(page, "jup")
        await scroll(page, "#out", 30, 1100); await page.wait_for_timeout(600)
        await hover(page, ".headline", 0, steps=26, fx=.4); await page.wait_for_timeout(1800)
        await hover(page, ".drv", 0, steps=24, fx=.4); await page.wait_for_timeout(2400)
        await hover(page, ".rul li", 0, steps=24, fx=.3); await page.wait_for_timeout(1300)
        await hover(page, ".rul li", 2, steps=14, fx=.3); await page.wait_for_timeout(1300)
        # click a citation (the volume-baseline one cites the OHLCV step)
        cites = await page.evaluate("() => [...document.querySelectorAll('#note .cite')].map(c => c.dataset.n)")
        idx = len(cites) - 1 - cites[::-1].index("3") if "3" in cites else 0
        await hover(page, "#note .cite", idx, steps=24); await page.wait_for_timeout(900)
        await click(page, "#note .cite", idx, steps=4); await page.wait_for_timeout(2400)
        await hover(page, ".st.hl .ep", 0, steps=24, fx=.35); await page.wait_for_timeout(2600)
        # riskier token from today's movers
        await scroll(page, 0, 0, 1000); await page.wait_for_timeout(500)
        await hover(page, "#movers .chip", 0, steps=26); await page.wait_for_timeout(700)
        await click(page, "#movers .chip", 0, steps=10)
        await page.wait_for_selector("#step-1", timeout=60000)
        for n in range(1, 8):
            await page.wait_for_selector(f"#step-{n}:not(.run)", timeout=90000)
            if n == 4:
                await scroll(page, "#step-3", 120, 900)
            await hover(page, f"#step-{n} li", 0, steps=12, fx=.3)
        await page.wait_for_selector(".drv", timeout=60000); await page.wait_for_timeout(500)
        await snap(page, "risky")
        await scroll(page, "#out", 30, 1100); await page.wait_for_timeout(500)
        await hover(page, ".headline", 0, steps=24, fx=.4); await page.wait_for_timeout(1800)
        nd = await page.evaluate("() => document.querySelectorAll('.drv').length")
        for i in range(min(nd, 4)):
            await hover(page, ".drv", i, steps=18, fx=.45); await page.wait_for_timeout(2200)
        if await page.evaluate("() => !!document.querySelector('.flagl li')"):
            await scroll(page, ".flagl", 260, 900)
            await hover(page, ".flagl li", 0, steps=20, fx=.4); await page.wait_for_timeout(2200)
        # Solana RPC cross-check
        last = await page.evaluate("() => document.querySelectorAll('.st').length")
        await scroll(page, f"#step-{last}", 220, 1300); await page.wait_for_timeout(500)
        await hover(page, f"#step-{last} .ep", 0, steps=24, fx=.35); await page.wait_for_timeout(1600)
        for i in range(3):
            await hover(page, f"#step-{last} li", i, steps=14, fx=.4); await page.wait_for_timeout(1600)
        await scroll(page, ".how", 200, 1200); await page.wait_for_timeout(3200)
        await page.evaluate(CARD_JS, [card("Why Did It Move?",
            "Seven checks · CoinGecko API + Solana RPC · ranked likely drivers · every number cited",
            "Live: " + LIVE + "<br>Code: " + REPO + "<br><span style='color:#6f7c8e;font-size:19px'>Data by CoinGecko API · Not financial advice</span>"), True])
        await page.wait_for_timeout(6500)
        await r.stop()
        await b.close()

asyncio.run(main())
