"""Plutus Pinterest auto-poster (Pinterest API v5, standard library only).

It posts every row of  Products/*/Marketing/Pinterest/Pinterest autopost queue.csv
whose "Publish date" (UTC) has arrived, once. (A separate file from the CSVs
uploaded by hand to Pinterest, so nothing is ever posted twice.) Build a queue
with  pins_csv.py --out "...\Pinterest autopost queue.csv". Run it every hour and new pins
go out on time with no manual work. Rows more than 2 days overdue are skipped,
so old or already-uploaded pins are never re-posted.

One-time setup (after Pinterest approves the app):
  1. Create plutus-pins/.env (never committed):
         PINTEREST_APP_ID=1650914
         PINTEREST_APP_SECRET=<from the app page>
  2. In the app's Configure tab add the redirect URI  http://localhost:8085/
  3. python tools/autopost.py login              (opens Pinterest, click Allow)
     or, for a token copied from the app page:
     python tools/autopost.py login --token <TOKEN> [--sandbox]

Commands:
  python tools/autopost.py boards                list boards (connection test)
  python tools/autopost.py run --dry-run         show what is due, post nothing
  python tools/autopost.py run                   post everything that is due
"""
import argparse
import base64
import csv
import datetime as dt
import http.server
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PRODUCTS = REPO.parent / "Products"
ENV_FILE = REPO / ".env"
TOKEN_FILE = REPO / "pinterest.token"
POSTED_LOG = REPO / "posted.log"
RUN_LOG = REPO / "autopost.log"

API = {"live": "https://api.pinterest.com/v5", "sandbox": "https://api-sandbox.pinterest.com/v5"}
REDIRECT = "http://localhost:8085/"
SCOPES = "boards:read,pins:read,pins:write,user_accounts:read"
CATCH_UP = dt.timedelta(days=2)


def log(msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M}  {msg}"
    print(line)
    with RUN_LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def env():
    vals = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    return vals


# ---------- HTTP ----------

def call(method, url, token=None, body=None, form=None, basic=None):
    headers = {}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(basic.encode()).decode()
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{method} {url} -> {e.code}: {e.read().decode(errors='replace')}") from None


# ---------- tokens ----------

def save_tokens(resp, sandbox, previous=None):
    now = time.time()
    tok = {
        "access_token": resp["access_token"],
        "refresh_token": resp.get("refresh_token") or (previous or {}).get("refresh_token"),
        "expires_at": now + resp.get("expires_in", 30 * 86400),
        "sandbox": sandbox,
    }
    TOKEN_FILE.write_text(json.dumps(tok, indent=2), encoding="utf-8")
    return tok


def token_request(form, sandbox):
    e = env()
    if not e.get("PINTEREST_APP_ID") or not e.get("PINTEREST_APP_SECRET"):
        sys.exit(f"Missing PINTEREST_APP_ID / PINTEREST_APP_SECRET in {ENV_FILE}")
    base = API["sandbox" if sandbox else "live"]
    return call("POST", f"{base}/oauth/token", form=form,
                basic=f"{e['PINTEREST_APP_ID']}:{e['PINTEREST_APP_SECRET']}")


def access_token():
    if not TOKEN_FILE.exists():
        sys.exit("Not logged in. Run: python tools/autopost.py login")
    tok = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    # refresh when less than 3 days remain
    if tok.get("refresh_token") and tok["expires_at"] - time.time() < 3 * 86400:
        resp = token_request({"grant_type": "refresh_token",
                              "refresh_token": tok["refresh_token"]}, tok["sandbox"])
        tok = save_tokens(resp, tok["sandbox"], tok)
        log("Access token refreshed.")
    return tok["access_token"], API["sandbox" if tok["sandbox"] else "live"]


def login(args):
    if args.token:
        save_tokens({"access_token": args.token, "expires_in": 30 * 86400}, args.sandbox)
        print("Token saved.")
        return
    e = env()
    state = secrets.token_urlsafe(16)
    url = "https://www.pinterest.com/oauth/?" + urllib.parse.urlencode({
        "client_id": e.get("PINTEREST_APP_ID", ""), "redirect_uri": REDIRECT,
        "response_type": "code", "scope": SCOPES, "state": state})
    got = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Plutus Publisher is connected. You can close this tab.</h2>")

        def log_message(self, *a):
            pass

    print("Opening Pinterest. Log in as Plutus and click Allow...")
    webbrowser.open(url)
    server = http.server.HTTPServer(("localhost", 8085), Handler)
    while "code" not in got and "error" not in got:
        server.handle_request()
    if got.get("state") != state or "code" not in got:
        sys.exit(f"Login failed: {got}")
    resp = token_request({"grant_type": "authorization_code", "code": got["code"],
                          "redirect_uri": REDIRECT, "continuous_refresh": "true"}, args.sandbox)
    save_tokens(resp, args.sandbox)
    print("Logged in. Tokens saved to", TOKEN_FILE.name)


# ---------- Pinterest ----------

def boards(token, base):
    out, bookmark = {}, None
    while True:
        q = {"page_size": 100, **({"bookmark": bookmark} if bookmark else {})}
        resp = call("GET", f"{base}/boards?" + urllib.parse.urlencode(q), token)
        out.update({b["name"]: b["id"] for b in resp.get("items", [])})
        bookmark = resp.get("bookmark")
        if not bookmark:
            return out


def due_rows(now):
    posted = set()
    if POSTED_LOG.exists():
        posted = {line.split("\t")[1] for line in POSTED_LOG.read_text(encoding="utf-8").splitlines() if "\t" in line}
    rows = []
    for f in sorted(PRODUCTS.glob("*/Marketing/Pinterest/Pinterest autopost queue.csv")):
        with f.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                when = r.get("Publish date", "").strip()
                if not when or r["Media URL"] in posted or not r["Media URL"].startswith("http"):
                    continue
                at = dt.datetime.strptime(when[:19], "%Y-%m-%dT%H:%M:%S")
                if at <= now and now - at <= CATCH_UP:
                    rows.append(r)
    return rows


def run(args):
    now = dt.datetime.utcnow()
    rows = due_rows(now)
    if not rows:
        log("Nothing due.")
        return
    if args.dry_run:
        for r in rows:
            log(f"DUE (dry run): {r['Title']}  ->  {r['Pinterest board']}")
        return
    token, base = access_token()
    board_ids = boards(token, base)
    for r in rows:
        bid = board_ids.get(r["Pinterest board"])
        if not bid:
            log(f"SKIPPED, board not found: '{r['Pinterest board']}' for {r['Title']}")
            continue
        pin = call("POST", f"{base}/pins", token, body={
            "board_id": bid,
            "title": r["Title"][:100],
            "description": r["Description"][:500],
            "link": r["Link"],
            "alt_text": r["Title"][:500],
            "media_source": {"source_type": "image_url", "url": r["Media URL"]},
        })
        with POSTED_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{now:%Y-%m-%dT%H:%M}\t{r['Media URL']}\t{pin.get('id')}\n")
        log(f"POSTED {pin.get('id')}: {r['Title']}")
        time.sleep(3)


def main():
    ap = argparse.ArgumentParser(description="Plutus Pinterest auto-poster")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("login")
    p.add_argument("--token")
    p.add_argument("--sandbox", action="store_true")
    sub.add_parser("boards")
    p = sub.add_parser("run")
    p.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        if args.cmd == "login":
            login(args)
        elif args.cmd == "boards":
            token, base = access_token()
            for name, bid in boards(token, base).items():
                print(f"{bid}  {name}")
        else:
            run(args)
    except RuntimeError as e:
        log(f"ERROR {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
