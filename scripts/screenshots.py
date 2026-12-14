"""Screenshots for the README: python scripts/screenshots.py [base_url] [mover_query]"""
import asyncio, sys
from pathlib import Path
from playwright.async_api import async_playwright
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8811"
RISKY = sys.argv[2] if len(sys.argv) > 2 else None
OUT = Path(__file__).resolve().parent.parent / (sys.argv[3] if len(sys.argv) > 3 else "media/shots"); OUT.mkdir(parents=True, exist_ok=True)
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        pg = await b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        await pg.goto(BASE + "/"); await pg.wait_for_selector("#movers .chip", timeout=60000)
        await pg.add_style_tag(content="html{scrollbar-width:none}")
        await pg.fill("#q", "JUP"); await pg.click("#go")
        await pg.wait_for_selector("#step-4:not(.run)", timeout=60000); await pg.wait_for_timeout(300)
        await pg.screenshot(path=str(OUT / "01-agent-trace.png"))
        await pg.wait_for_selector(".drv", timeout=60000); await pg.wait_for_timeout(600)
        await pg.evaluate("scrollTo(0, 200)"); await pg.wait_for_timeout(300)
        await pg.screenshot(path=str(OUT / "02-note-with-citations.png"))
        q = RISKY or await pg.eval_on_selector("#movers .chip", "e => e.textContent")
        if RISKY:
            await pg.fill("#q", RISKY); await pg.click("#go")
        else:
            await pg.click("#movers .chip")
        await pg.wait_for_selector(".drv", timeout=90000); await pg.wait_for_timeout(600)
        await pg.evaluate("scrollTo(0, 200)"); await pg.wait_for_timeout(300)
        await pg.screenshot(path=str(OUT / "03-risky-token-flags.png"))
        print(await pg.evaluate("() => document.querySelector('#note').innerText"))
        await b.close()
asyncio.run(main())
