"""Copy a product's pin images into this repo, push them, and record their public links.

Usage (from the repo folder):
    python tools/publish_pins.py "01 - Universal AI Cookbook 2027" cookbook

1. Copies Products/<product>/Marketing/Pinterest/Pin N - <title>.jpg
   to <slug>/pin-NN-<title-slug>.jpg in this repo.
2. Commits and pushes (as Plutus, using the Plutus GitHub login).
3. Writes "Pin image links.txt" next to the pins (read by pins_csv.py).
4. Checks every link opens as an image.
"""
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PRODUCTS = REPO.parent / "Products"


def git(*args):
    return subprocess.run(["git", *args], cwd=REPO, check=True,
                          capture_output=True, text=True).stdout.strip()


def raw_base():
    # remote looks like https://github.com/<user>/plutus-pins.git
    remote = git("remote", "get-url", "origin")
    user, repo = re.search(r"github\.com[/:]([^/]+)/([^/.]+)", remote).groups()
    return f"https://raw.githubusercontent.com/{user}/{repo}/main"


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def is_image(url):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status == 200 and r.headers.get_content_type().startswith("image/")
    except Exception:
        return False


def main(product, slug):
    src = PRODUCTS / product / "Marketing" / "Pinterest"
    dest = REPO / slug
    dest.mkdir(exist_ok=True)
    base = raw_base()

    links = []
    for f in sorted(src.glob("Pin *.jpg"), key=lambda p: int(p.name.split()[1])):
        num, title = re.match(r"Pin (\d+) - (.+)\.jpg$", f.name).groups()
        name = f"pin-{int(num):02d}-{slugify(title)}.jpg"
        shutil.copyfile(f, dest / name)
        links.append((f.name, f"{base}/{slug}/{name}"))

    git("add", slug)
    if git("status", "--porcelain", slug):
        git("commit", "-q", "-m", f"Add {slug} pins")
    git("push", "-q", "-u", "origin", "main")

    (src / "Pin image links.txt").write_text(
        "".join(f"{name} = {url}\n" for name, url in links), encoding="utf-8")
    print(f"Pushed {len(links)} pins; links saved to {src / 'Pin image links.txt'}")

    time.sleep(5)  # raw.githubusercontent.com can lag a few seconds after a push
    bad = [url for _, url in links if not is_image(url)]
    for url in bad:
        print("NOT REACHABLE YET:", url)
    print("All links open as images." if not bad else f"{len(bad)} link(s) failed; rerun in a minute.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
