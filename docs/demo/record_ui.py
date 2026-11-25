"""Record the board as a GIF: `uv run --with playwright --with pillow python docs/demo/record_ui.py REPO`.
Once: `uv run --with playwright playwright install chromium`. Needs Temporal, `graphtory worker`, `graphtory mcp` and `graphtory ui` running (see the README quickstart).
Starts a scripted-agent run, drives the board with a real browser (opens the graph, approves each gate from the
page) and stitches screenshots of what it sees into docs/assets/demo-ui.gif."""
import io
import subprocess
import sys
import time
import urllib.request
import json

from PIL import Image
from playwright.sync_api import sync_playwright

BOARD = "http://127.0.0.1:7802"
OUT = "docs/assets/demo-ui.gif"
GATES = {"plan_gate", "team_review", "merge_gate"}


def status(run):
    return json.load(urllib.request.urlopen(f"{BOARD}/api/runs/{run}"))


def main(repo: str) -> int:
    frames: list[Image.Image] = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(viewport={"width": 1280, "height": 800}, color_scheme="dark")

        def snap(n=1):
            png = page.screenshot()
            for _ in range(n):
                frames.append(Image.open(io.BytesIO(png)).convert("RGB"))

        page.goto(BOARD)
        page.wait_for_timeout(600)
        snap(2)
        run = subprocess.run(["graphtory", "run", "--repo", repo, "--title", "fix add(): returns a - b", "--test-cmd", "true",
                              "--agent", "fake", "--solo"], capture_output=True, text=True, check=True).stdout.strip()
        page.wait_for_selector("a.tile", timeout=15000)
        page.wait_for_timeout(800)
        snap(3)
        page.locator("a.tile").first.click()
        page.wait_for_selector("svg.graph")
        page.wait_for_timeout(500)
        snap(2)
        done = set()
        deadline = time.time() + 120
        while time.time() < deadline:
            v = status(run)
            if v["status"] in ("pass", "fail", "killed"):
                break
            for n, s in v["states"].items():
                if n in GATES and s == "waiting" and n not in done:
                    snap(2)
                    page.locator(f'[aria-label^="{n},"]').click()
                    page.wait_for_timeout(400)
                    snap(3)
                    page.get_by_label("Your name").fill("bob")
                    snap()
                    page.get_by_role("button", name="Approve", exact=True).click()
                    done.add(n)
                    page.wait_for_timeout(500)
                    snap(2)
            page.wait_for_timeout(700)
            snap()
        page.wait_for_timeout(2500)
        page.mouse.move(0, 0)
        snap(1)
        page.locator("table").scroll_into_view_if_needed()
        page.wait_for_timeout(400)
        snap(4)
        b.close()
    small = [f.resize((960, 600), Image.LANCZOS).quantize(colors=64, method=Image.Quantize.MEDIANCUT) for f in frames]
    small[0].save(OUT, save_all=True, append_images=small[1:], duration=[700] * (len(small) - 1) + [2500], loop=0, optimize=True)
    print(f"{OUT}: {len(small)} frames, run {run} -> {status(run)['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
