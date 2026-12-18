"""Record the README demo (GIF + identical MP4) and the two README screenshots from the demo vault.

    python scripts/make_demo_vault.py
    python scripts/record_demo.py [--frames-only]

Needs Playwright for Python (`pip install playwright`; it drives the installed Microsoft Edge headless, so
no browser download) and ffmpeg on PATH. Nothing here touches a real vault: the UI is served in-process
from demo_vault/ with a throwaway index folder.

Frames are captured on a virtual clock: requestAnimationFrame and performance.now are replaced in the page,
and the script advances time by exactly 20 ms per animation frame, two frames per captured frame. So the
video runs at a steady 25 fps no matter how long a screenshot takes, and the GIF (4 cs per frame) and the
MP4 (25 fps) have the same frames with the same timing. The MP4 is encoded from the finished GIF, so it is
the GIF itself in H.264/yuv420p.

Outputs: assets/demo.gif, assets/screenshot-graph.png, assets/screenshot-memories.png and
screenshots/demo/demo.mp4 (screenshots/ is git-ignored).
"""
from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cortel.config import Settings  # noqa: E402
from cortel.ui import make_server  # noqa: E402

VAULT = ROOT / "demo_vault"
GIF = ROOT / "assets" / "demo.gif"
MP4 = ROOT / "screenshots" / "demo" / "demo.mp4"
SHOT_GRAPH = ROOT / "assets" / "screenshot-graph.png"
SHOT_MEMORIES = ROOT / "assets" / "screenshot-memories.png"

VIEW = {"width": 1200, "height": 750}
FPS, TICK_MS, TICKS_PER_FRAME = 25, 20, 2
GIF_WIDTH = 960
HUB_TITLE = "Feed ranking v3: per-user blend of recency and affinity"

VIRTUAL_CLOCK = """
(() => {
  let t = 1000; let q = [];
  const realNow = performance.now.bind(performance);
  window.requestAnimationFrame = (cb) => { q.push(cb); return q.length; };
  window.cancelAnimationFrame = () => {};
  performance.now = () => t;
  // Remember where nodes (arcs) and labels are drawn, in CSS pixels, so the script can click a node.
  const P = CanvasRenderingContext2D.prototype, arc = P.arc, fill = P.fillText;
  window.__arcs = []; window.__labels = []; let fresh = true;
  const begin = () => { if (!fresh) { window.__arcs = []; window.__labels = []; fresh = true; } };  // keep the last drawn frame
  const css = (ctx, x, y) => { const m = ctx.getTransform(), d = window.devicePixelRatio || 1;
    const o = ctx.canvas.getBoundingClientRect ? ctx.canvas.getBoundingClientRect() : { left: 0, top: 0 };
    return { x: o.left + (m.a * x + m.c * y + m.e) / d, y: o.top + (m.b * x + m.d * y + m.f) / d,
             k: Math.hypot(m.a, m.b) / d }; };
  P.arc = function (x, y, r, ...rest) { begin(); const p = css(this, x, y); window.__arcs.push({ x: p.x, y: p.y, r: r * p.k });
    return arc.call(this, x, y, r, ...rest); };
  P.fillText = function (text, x, y, ...rest) { begin(); const p = css(this, x, y);
    window.__labels.push({ text, x: p.x, y: p.y, w: this.measureText(text).width * p.k });
    return fill.call(this, text, x, y, ...rest); };
  window.__vt = { step(ms) { t += ms; fresh = false; const cbs = q; q = [];
    for (const cb of cbs) cb(t); } };
})();
"""

CURSOR = """
(() => {
  const c = document.createElement("div"); c.id = "demoCursor";
  c.innerHTML = '<svg width="26" height="26" viewBox="0 0 24 24"><path d="M4 2l15 10.5-6.6 1.3 3.9 7.2-2.9 1.5-3.9-7.3L4 20z" '
    + 'fill="#fff" stroke="#130E12" stroke-width="1.4" stroke-linejoin="round"/></svg><i></i>';
  Object.assign(c.style, { position: "fixed", left: "0", top: "0", zIndex: 99999, pointerEvents: "none",
    transform: "translate(-100px,-100px)", filter: "drop-shadow(0 2px 3px rgba(0,0,0,.45))" });
  const ring = c.querySelector("i");
  Object.assign(ring.style, { position: "absolute", left: "-14px", top: "-14px", width: "28px", height: "28px",
    borderRadius: "50%", border: "2px solid #EE96AE", opacity: "0" });
  document.body.appendChild(c);
  window.__cursor = (x, y, pulse, alpha = 1) => { c.style.transform = `translate(${x}px,${y}px)`; c.style.opacity = String(alpha);
    ring.style.opacity = String(pulse); ring.style.transform = `scale(${1 + (1 - pulse) * 0.9})`; };
})();
"""


def serve(tmp: Path):
    settings = Settings(vault_dir=VAULT.resolve(), db_path=tmp / "demo.db", embedder="hash")
    httpd = make_server(settings, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"


def ease(u: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, u)))


class Recorder:
    def __init__(self, page, frames: Path):
        self.page, self.frames, self.n = page, frames, 0

    def step(self, ticks: int = 1):
        self.page.evaluate(f"for (let i = 0; i < {ticks}; i++) __vt.step({TICK_MS})")

    def frame(self):
        self.step(TICKS_PER_FRAME)
        self.page.screenshot(path=str(self.frames / f"f{self.n:04d}.png"))
        self.n += 1

    def tooltip(self, x: float, y: float) -> str:
        self.page.mouse.move(x, y)
        return self.page.evaluate("(t => t.hidden ? '' : t.textContent)(document.getElementById('gTip'))")

    def hub_position(self) -> tuple[float, float]:
        """Centre of the hub node, from the last drawn frame: the arcs nearest the hub's label are tried
        with the real hover hit-test until the tooltip names the hub. Advances no time."""
        arcs, labels = self.page.evaluate("[__arcs, __labels]")
        found = [lb for lb in labels if len(lb["text"]) > 8 and HUB_TITLE.startswith(lb["text"].rstrip("\u2026").strip())]
        if not found:
            raise RuntimeError(f"hub label not drawn; labels: {[lb['text'] for lb in labels]}")
        label = found[0]
        cx, cy = label["x"] + label["w"] / 2, label["y"] + 7

        for a in sorted((a for a in arcs if a["r"] >= 2), key=lambda a: math.hypot(a["x"] - cx, (a["y"] - cy) * 3))[:40]:
            if HUB_TITLE in self.tooltip(a["x"], a["y"]):
                return a["x"], a["y"]
        raise RuntimeError("no drawn node answers to the hub's title")


def record(page, url: str, frames: Path) -> int:
    rec = Recorder(page, frames)
    page.goto(url + "?theme=dark#/graph")
    page.wait_for_load_state("networkidle")
    page.evaluate(CURSOR)
    rec.step(400)  # load and settle the live graph (8 s of virtual time) before the camera rolls
    page.click("#gPlay")  # Growth Replay at 1x: 10.4 s for this vault
    rec.step(25)  # roll from the first few stars rather than an empty sky
    seconds = lambda s: int(round(s * FPS))  # noqa: E731
    replay_on = True
    while replay_on:
        rec.frame()
        replay_on = page.evaluate("document.getElementById('gPlay').textContent === 'Pause'")
        if rec.n > seconds(12):
            raise RuntimeError("replay did not finish")
    for _ in range(seconds(0.5)):  # settle on the finished constellation
        rec.frame()
    # glide the cursor in from the lower right onto the hub, hover (tooltip), click
    hx, hy = rec.hub_position()  # the camera has settled, so the hub stays put from here on
    start = (VIEW["width"] - 140, VIEW["height"] - 70)
    page.mouse.move(*start)
    glide = seconds(0.9)
    for i in range(glide):
        u = ease((i + 1) / glide)
        x, y = start[0] + (hx - start[0]) * u, start[1] + (hy - start[1]) * u
        page.evaluate(f"__cursor({x}, {y}, 0)")
        page.mouse.move(x, y)
        rec.frame()
    for _ in range(seconds(0.3)):
        rec.frame()
    tip = page.evaluate("document.getElementById('gTip').textContent")
    if HUB_TITLE not in tip:
        raise RuntimeError(f"cursor is not on the hub (tooltip: {tip!r})")
    page.mouse.click(hx, hy)
    if HUB_TITLE not in page.inner_text("#gPanel"):
        raise RuntimeError("the hub's panel did not open")
    for i in range(seconds(2.3)):  # focused neighbourhood + Decision evolution panel
        fade = min(1.0, max(0.0, (i - 10) / 12))  # the camera re-centres on the hub: let the pointer go
        page.evaluate(f"__cursor({hx}, {hy}, {max(0.0, 1 - i / 8)}, {1 - fade})")
        rec.frame()
    return rec.n


def screenshots(browser, url: str) -> None:
    hub = "_".join(next(VAULT.rglob("*feed-ranking-v3*.md")).name.split("_")[:2])  # the hub's id, e.g. dec_427e35
    for theme, route, out in (("dark", "#/graph", SHOT_GRAPH), ("light", f"#/memory/{hub}", SHOT_MEMORIES)):
        ctx = browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=2)
        ctx.add_init_script(VIRTUAL_CLOCK)
        page = ctx.new_page()
        page.goto(url + f"?theme={theme}{route}")
        page.wait_for_load_state("networkidle")
        page.evaluate("for (let i = 0; i < 500; i++) __vt.step(20)")
        page.wait_for_timeout(400)
        page.screenshot(path=str(out))
        ctx.close()


def encode(frames: Path, n: int) -> None:
    tmp = frames.parent
    scale = f"scale={GIF_WIDTH}:-1:flags=lanczos"
    # One global palette for every frame (no colour pumping) and ordered dithering (stable from frame to
    # frame, so no shimmering); only the changed rectangle of each frame is re-dithered.
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(frames / "f%04d.png"),
                    "-vf", f"{scale},palettegen=max_colors=256:stats_mode=full", str(tmp / "palette.png")],
                   check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(frames / "f%04d.png"),
                    "-i", str(tmp / "palette.png"), "-lavfi",
                    f"{scale}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle",
                    "-loop", "0", str(GIF)], check=True)
    MP4.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(GIF),
                    "-c:v", "libx264", "-preset", "slow", "-crf", "12", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", "-r", str(FPS), str(MP4)], check=True)


def main() -> int:
    from playwright.sync_api import sync_playwright

    if not any(VAULT.rglob("*.md")):
        print("demo_vault/ is empty: run scripts/make_demo_vault.py first", file=sys.stderr)
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="cortel-demo-"))
    frames = tmp / "frames"
    frames.mkdir()
    httpd, url = serve(tmp)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            ctx = browser.new_context(viewport=VIEW, device_scale_factor=1)
            ctx.add_init_script(VIRTUAL_CLOCK)
            n = record(ctx.new_page(), url, frames)
            ctx.close()
            screenshots(browser, url)
            browser.close()
        print(f"captured {n} frames ({n / FPS:.1f} s at {FPS} fps)")
        if "--frames-only" in sys.argv:
            print(f"frames in {frames}")
            return 0
        encode(frames, n)
        print(f"wrote {GIF} ({GIF.stat().st_size / 1e6:.1f} MB) and {MP4} ({MP4.stat().st_size / 1e6:.1f} MB)")
    finally:
        httpd.shutdown()
        if "--frames-only" not in sys.argv:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
