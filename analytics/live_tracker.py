"""
live_tracker.py - saves TikTok LIVE auction numbers (stock, sold, unsold, GMV) per listing.

It opens the LIVE dashboard page in its own Chrome, logged in as you, and reads the same
data the page loads (".../insights/workbench/live/detail/auction/list"). Nothing is changed on TikTok.

  python analytics/live_tracker.py login [ACCOUNT]       # once per LIVE account: Chrome opens, log in, press Enter
                                                         # (no ACCOUNT = allstarelitehq; others saved in data/logins/)
  python analytics/live_tracker.py snap ROOM_ID [--account=NAME]   # save numbers for a stream
  python analytics/live_tracker.py snap ROOM_ID --show   # same, but you can watch the browser
  python analytics/live_tracker.py report ROOM_ID        # show every saved snapshot + change since the previous one
  python analytics/live_tracker.py push [ROOM_ID...] [--dry]      # no ROOM_IDs = find what is live now on each account
                                                                  # in TT_LIVE_ACCOUNTS (.env, default allstarelitehq)
                                                                  # + any "ROOM_ID ACCOUNT" lines in data/rooms.txt
  python analytics/live_tracker.py live                           # just show what is live right now
  python analytics/live_tracker.py test-alert                     # send a test alert email
  python analytics/live_tracker.py resend ROOM_ID [--account=NAME] # send every saved reading of a stream again
  Each reading sent: {"as_of": reading time, "sent_at", "rooms": [{room_id, account, seq, as_of, prev_as_of,
    rounds, sold, unsold, gmv, stock, since_prev: {rounds, sold, unsold, gmv}, listings, live, final}]}
  Totals are the truth; since_prev is only for checking. Unsent readings wait in data/outbox.json.
                                               # save now and send running totals to REPS_URL (run every 5 min)
                                               #   {"as_of": unix, "rooms": [{"room_id", "account", "creator_id", "rounds", "sold",
                                               #     "unsold", "gmv", "stock", "listings": [{listing_id, listing, position,
                                               #     pinned, stock, sold, unsold, rounds, gmv}]}]}
                                               #   rounds = sold + unsold (every auction run), totals for the stream so far
                                               #   account names: TT_ACCOUNTS=creator_id:username,... in .env
  python analytics/live_tracker.py hourly ROOM_ID [ROOM_ID...] [--dry]
                                               # save now, work out the last hour's reps and send them to REPS_URL
                                               # (--dry = print what would be sent, send nothing)

Reps for the hour = (sold now - sold an hour ago) + (unsold now - unsold an hour ago), per listing.
Settings in the project .env:  REPS_URL=https://<your-app>.vercel.app/api/reps   REPS_KEY=<shared secret>

Run from the project folder:  python analytics/live_tracker.py ...
Data + saved login go in analytics/data/ (git-ignored, never committed).
"""
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"                   # analytics/data is git-ignored
DATA.mkdir(exist_ok=True)
PROFILE = DATA / "tt-profile"          # saved login (cookies) - keep private, never share this folder
DB = DATA / "live_tracker.db"
STATE = DATA / "tt-login.json"         # saved login cookies of the first account (allstarelitehq)
LOGINS = DATA / "logins"               # one saved login per LIVE account: logins/<account>.json
DEFAULT_ACCOUNT = "allstarelitehq"


def login_path(acct):
    acct = acct or DEFAULT_ACCOUNT
    return STATE if acct == DEFAULT_ACCOUNT else LOGINS / f"{acct}.json"


def profile_path(acct):
    acct = acct or DEFAULT_ACCOUNT
    return PROFILE if acct == DEFAULT_ACCOUNT else DATA / f"tt-profile-{acct}"
PAGE = "https://shop.tiktok.com/workbench/live/overview?room_id={room}&region=us"
API_PART = "/insights/workbench/live/detail/auction/list"


def db():
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS snapshots (
        taken_at TEXT, room_id TEXT, creator_id TEXT, segment_id TEXT, segment_name TEXT,
        stock INTEGER, sold INTEGER, unsold INTEGER, gmv REAL)""")
    cols = {r[1] for r in con.execute("PRAGMA table_info(snapshots)")}
    for c in ("is_pinned", "position"):
        if c not in cols:
            con.execute(f"ALTER TABLE snapshots ADD COLUMN {c} INTEGER")
    return con


def browser(p, show, acct=None):
    return p.chromium.launch_persistent_context(
        str(profile_path(acct)), headless=not show, viewport={"width": 1440, "height": 900},
        args=["--disable-blink-features=AutomationControlled"])


def login(acct=None):
    acct = acct or DEFAULT_ACCOUNT
    LOGINS.mkdir(exist_ok=True)
    with sync_playwright() as p:
        ctx = browser(p, show=True, acct=acct)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://shop.tiktok.com/workbench/live/overview?region=us")
        input(f"\nLog in for LIVE account '{acct}' in the Chrome window that opened.\n"
              "When you can see that account's LIVE dashboard, come back here and press Enter... ")
        # Session cookies are dropped when Chrome closes, so save them to a file as well.
        ctx.storage_state(path=str(login_path(acct)))
        ctx.close()
    print(f"Login for '{acct}' saved to {login_path(acct)}")


SESSION_PAGE = "https://shop.tiktok.com/streamer/live/session"
LIVE_INFO_PART = "/streamer_desktop/live_room_info/get"


def discover(accts, show=False):
    """For each LIVE account, open its LIVE sessions page and read the room that is live right now.
    Returns ({room_id: account}, problems[(account, reason)])."""
    found, problems = {}, []
    with sync_playwright() as p:
        for acct in accts:
            lp = login_path(acct)
            if not lp.exists():
                problems.append((acct, "no saved login"))
                continue
            ctx = browser(p, show, acct)
            ctx.add_cookies(json.loads(lp.read_text()).get("cookies", []))
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                with page.expect_response(lambda r: LIVE_INFO_PART in r.url, timeout=60000) as info:
                    page.goto(SESSION_PAGE, wait_until="domcontentloaded")
                data = (info.value.json() or {}).get("data") or {}
                live = data.get("live_room_info") or {}
                room = str(live.get("room_id") or data.get("room_id") or "").strip()
                if room and room != "0":
                    found[room] = acct
                    print(f"[{acct}] live now: room {room}  '{live.get('room_title', '')}'")
                else:
                    print(f"[{acct}] not live right now")
            except PwTimeout:
                if any(w in page.url for w in ("login", "account", "business.tiktokshop.com")):
                    problems.append((acct, "login expired"))
                    print(f"! [{acct}] login expired. On the Mac run: python analytics/live_tracker.py login {acct}")
                else:
                    problems.append((acct, "live info did not load"))
                    print(f"! [{acct}] could not read the current live (page: {page.url[:80]})")
            ctx.close()
    return found, problems


def snap(rooms, show, accounts=None):
    """Reads each room with the saved login of its LIVE account (accounts: {room_id: account}).
    Returns {"ok": [rooms read], "failed": [(room, reason)], "login_expired": bool, "expired_accounts": [...]}."""
    status = {"ok": [], "failed": [], "login_expired": False, "expired_accounts": []}
    con = db()
    taken_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    status["taken_at"] = taken_at
    groups = {}
    for room in rooms:
        groups.setdefault((accounts or {}).get(str(room), DEFAULT_ACCOUNT), []).append(room)
    with sync_playwright() as p:
        for acct, acct_rooms in groups.items():
            lp = login_path(acct)
            if not lp.exists():
                print(f"! No saved login for account '{acct}'. On the Mac run: python analytics/live_tracker.py login {acct}")
                status["login_expired"] = True
                status["expired_accounts"].append(acct)
                continue
            ctx = browser(p, show, acct)
            ctx.add_cookies(json.loads(lp.read_text()).get("cookies", []))
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            acct_ok = []
            for room in acct_rooms:
                ok = read_room(page, con, taken_at, room, acct, status)
                if ok == "expired":
                    break
                if ok:
                    acct_ok.append(room)
            if acct_ok and acct not in status["expired_accounts"]:
                # keep the saved login fresh: TikTok renews cookies while we use them
                try:
                    ctx.storage_state(path=str(lp))
                except Exception:
                    pass
            ctx.close()
    return status


def read_room(page, con, taken_at, room, acct, status):
    def is_ours(r):
        if API_PART not in r.url or r.request.method != "POST":
            return False
        try:
            body = json.loads(r.request.post_data or "{}")
            return str(body["request"]["room_filter"]["room_id"]) == str(room)
        except Exception:
            return False
    try:
        with page.expect_response(is_ours, timeout=90000) as info:
            page.goto(PAGE.format(room=room), wait_until="domcontentloaded")
            # The Products box opens on "Buy now"; the auction numbers load when "Auction" is clicked.
            for _ in range(20):
                tabs = page.get_by_text(re.compile(r"^\s*Auction\s*\d+\s*$"))
                if tabs.count():
                    for i in range(tabs.count()):
                        try:
                            tabs.nth(i).click(timeout=3000)
                        except Exception:
                            pass
                    break
                page.wait_for_timeout(2000)
        resp = info.value
    except PwTimeout:
        if any(w in page.url for w in ("login", "account", "business.tiktokshop.com", "/streamer/")):
            print(f"! Room {room}: the login for '{acct}' can't open it (expired, or the room belongs to another account). "
                  f"Run on the Mac: python analytics/live_tracker.py login {acct}")
            status["login_expired"] = True
            status["expired_accounts"].append(acct)
            status["failed"].append((room, f"login '{acct}' expired or wrong account"))
            return "expired"
        print(f"! Room {room}: the auction data did not load within 90s (page: {page.url[:80]})")
        try:
            page.screenshot(path=str(DATA / f"fail-{acct}.png"))
            print(f"  screenshot saved: analytics/data/fail-{acct}.png")
        except Exception:
            pass
        status["failed"].append((room, "data did not load"))
        return False
    data = resp.json()
    if data.get("code") != 0:
        print(f"! Room {room}: TikTok answered code {data.get('code')} {data.get('message')}")
        status["failed"].append((room, f"TikTok code {data.get('code')}"))
        return False
    body = json.loads(resp.request.post_data or "{}")
    creator = str(body.get("request", {}).get("room_filter", {}).get("creator_id", ""))
    segs = (data.get("data") or {}).get("auction_segments") or []
    rows = []
    for s in segs:
        gmv = float(((s.get("direct_gmv_usd") or {}).get("amount")) or 0)
        rows.append((taken_at, str(room), creator, str(s.get("segment_id")), s.get("segment_name"),
                     int(s.get("quantity_product") or 0), int(s.get("sold_product") or 0),
                     int(s.get("failed_product") or 0), gmv,
                     1 if s.get("is_pinned") else 0, int(s.get("product_number") or 0)))
    con.executemany("""INSERT INTO snapshots (taken_at, room_id, creator_id, segment_id, segment_name,
                       stock, sold, unsold, gmv, is_pinned, position) VALUES (?,?,?,?,?,?,?,?,?,?,?)""", rows)
    con.commit()
    status["ok"].append(room)
    print(f"\nRoom {room}  (account {acct} / {creator})  saved {len(rows)} listings at {taken_at} UTC")
    print(f"  {'Listing':<34}{'Stock':>7}{'Sold':>7}{'Unsold':>8}{'GMV':>12}")
    for r in rows:
        print(f"  {str(r[4])[:33]:<34}{r[5]:>7}{r[6]:>7}{r[7]:>8}{r[8]:>12,.2f}")
    return True


def previous(con, room, segment_id, before, min_age_min=40):
    """Latest snapshot of this listing taken at least ~40 min before `before` (so we compare to ~1 hour ago)."""
    return con.execute("""SELECT taken_at, sold, unsold, gmv FROM snapshots
                          WHERE room_id=? AND segment_id=? AND taken_at <= datetime(?, ?)
                          ORDER BY taken_at DESC LIMIT 1""",
                       (str(room), str(segment_id), before, f"-{min_age_min} minutes")).fetchone()


def hourly(rooms, dry):
    import os, urllib.request
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE.parent / ".env")
    except Exception:
        pass
    url, key = os.getenv("REPS_URL", ""), os.getenv("REPS_KEY", "")
    snap(rooms, show=False)
    con = db()
    for room in rooms:
        latest = con.execute("SELECT MAX(taken_at) FROM snapshots WHERE room_id=?", (str(room),)).fetchone()[0]
        if not latest:
            continue
        rows = con.execute("""SELECT creator_id, segment_id, segment_name, stock, sold, unsold, gmv
                              FROM snapshots WHERE room_id=? AND taken_at=?""", (str(room), latest)).fetchall()
        listings, tot = [], {"sold": 0, "unsold": 0, "reps": 0, "gmv": 0.0}
        since = None
        for creator, sid, name, stock, sold, unsold, gmv in rows:
            prev = previous(con, room, sid, latest)
            if prev:
                since = since or prev[0]
                d_sold, d_unsold, d_gmv = sold - prev[1], unsold - prev[2], round(gmv - prev[3], 2)
            else:   # first time we see this listing: count everything so far
                d_sold, d_unsold, d_gmv = sold, unsold, round(gmv, 2)
            reps = d_sold + d_unsold
            listings.append({"segment_id": sid, "listing": name, "stock": stock, "sold_total": sold,
                             "unsold_total": unsold, "gmv_total": gmv, "sold": d_sold, "unsold": d_unsold,
                             "reps": reps, "gmv": d_gmv, "first_seen": prev is None})
            tot["sold"] += d_sold; tot["unsold"] += d_unsold; tot["reps"] += reps; tot["gmv"] = round(tot["gmv"] + d_gmv, 2)
        payload = {"room_id": str(room), "creator_id": rows[0][0] if rows else "",
                   "period_start_utc": since, "period_end_utc": latest, "totals": tot, "listings": listings}
        print(f"\nRoom {room}: {since or 'stream start'} -> {latest} UTC   "
              f"reps {tot['reps']}  (sold {tot['sold']} + unsold {tot['unsold']})   GMV {tot['gmv']:,.2f}")
        if dry or not url:
            print(("  (dry run) " if dry else "  ! REPS_URL not set in .env - nothing sent. ") + "Would send:")
            print(json.dumps(payload, indent=2)[:2000])
            continue
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                print(f"  sent to {url} -> {r.status}")
        except Exception as e:
            print(f"  ! sending failed: {e}")


ROOMS_FILE = DATA / "rooms.txt"      # one line per stream: "ROOM_ID ACCOUNT" (# = comment); account defaults to allstarelitehq
ALERT_STATE = DATA / "alert_state.json"
ACTIVE_FILE = DATA / "active_rooms.json"   # streams that were live on the last run (to catch the final totals)


def load_env():
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE.parent / ".env")
    except Exception:
        pass


def rooms_from_file():
    if not ROOMS_FILE.exists():
        return []
    out = []
    for line in ROOMS_FILE.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            parts = line.split()
            out.append((parts[0], parts[1] if len(parts) > 1 else DEFAULT_ACCOUNT))
    return out    # [(room_id, account)]


def alert(kind, message):
    """Email alert (ALERT_SMTP_* in .env) and/or phone alert via ntfy.sh (NTFY_TOPIC). Same kind of alert at most once every 3 hours;
    kind=None sends a 'back to normal' only if a problem was alerted before."""
    import os, time, urllib.request
    topic = os.getenv("NTFY_TOPIC", "").strip()
    try:
        st = json.loads(ALERT_STATE.read_text())
    except Exception:
        st = {}
    now = time.time()
    if kind is None:
        if not st.get("open"):
            return
        st = {"open": False}
        title, msg = "LIVE tracker OK again", message
    else:
        if st.get("open") and st.get("kind") == kind and now - st.get("at", 0) < 3 * 3600:
            return
        st = {"open": True, "kind": kind, "at": now}
        title, msg = "LIVE tracker problem", message
    ALERT_STATE.write_text(json.dumps(st))
    print(f"[alert] {title}: {msg}")
    send_email(title, msg)
    if not topic:
        return
    try:
        req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=msg.encode(), method="POST",
                                     headers={"Title": title, "Priority": "high" if kind else "default"})
        urllib.request.urlopen(req, timeout=15, context=ssl_ctx())
    except Exception as e:
        print(f"  ! alert not sent: {e}")


ALERT_AFTER_RUNS = 3          # a problem must last 3 runs in a row (~15 min) before an email



def report_problems(problems):
    """problems: {key: plain message} found this run. Emails only problems seen 3 runs in a row,
    emails each problem once, and sends one 'fixed' line when a problem that was emailed goes away."""
    import time
    try:
        st = json.loads(ALERT_STATE.read_text()).get("problems", {})
    except Exception:
        st = {}
    now, new_lines, fixed_lines = time.time(), [], []
    for k, msg in problems.items():
        p = st.get(k, {"count": 0, "sent_at": 0})
        p["count"] += 1
        p["msg"] = msg
        if p["count"] >= ALERT_AFTER_RUNS and not p.get("sent_at"):     # one email per problem, no reminders
            new_lines.append(msg)
            p["sent_at"] = now
        st[k] = p
    for k in [k for k in st if k not in problems]:
        if st[k].get("sent_at"):
            fixed_lines.append(st[k]["msg"].split(":")[0] + ": working again.")
        del st[k]
    try:
        ALERT_STATE.write_text(json.dumps({"problems": st}))
    except Exception:
        pass
    if new_lines or fixed_lines:
        parts = []
        if new_lines:
            parts.append("PROBLEM (for 15+ min):\n- " + "\n- ".join(new_lines))
        if fixed_lines:
            parts.append("FIXED:\n- " + "\n- ".join(fixed_lines))
        subject = "LIVE tracker: problem" if new_lines else "LIVE tracker: fixed"
        print(f"[alert] {subject}")
        send_email(subject, "\n\n".join(parts))


def login_help(acct):
    cmd = "login" if acct == DEFAULT_ACCOUNT else f"login {acct}"
    return (f"{acct}: TikTok login needed. On the Mac run: python analytics/live_tracker.py {cmd} "
            f"- then copy the login file to the server.")


def send_email(subject, body):
    """Email alert through Gmail. .env: ALERT_SMTP_USER (Gmail address), ALERT_SMTP_PASS (Gmail app password),
    ALERT_EMAIL_TO (comma list; defaults to ALERT_SMTP_USER)."""
    import os, smtplib
    from email.message import EmailMessage
    user = os.getenv("ALERT_SMTP_USER", "").strip()
    pw = os.getenv("ALERT_SMTP_PASS", "").replace(" ", "").strip()
    to = [a.strip() for a in os.getenv("ALERT_EMAIL_TO", user).split(",") if a.strip()]
    if not (user and pw and to):
        return
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, f"TikTok LIVE tracker <{user}>", ", ".join(to)
    m.set_content(body + "\n\n(Sent by the LIVE reps tracker on the warehouse server.)")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl_ctx(), timeout=20) as srv:
            srv.login(user, pw)
            srv.send_message(m)
        print(f"  alert emailed to {', '.join(to)}")
    except Exception as e:
        print(f"  ! alert email not sent: {e}")


def ssl_ctx():
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


OUTBOX = DATA / "outbox.json"       # readings not yet confirmed by the reps endpoint (sent oldest first)
FINAL_RETRY_HOURS = 2               # keep trying to read an ended stream's final totals for this long


def unix(taken_at):
    return int(datetime.strptime(taken_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


def room_record(con, room, taken_at, account, final):
    """One stream's running totals at one reading, plus seq / prev_as_of / since_prev.
    Built only from the saved snapshots, so a resend gives exactly the same record."""
    rows = con.execute("""SELECT creator_id, segment_id, segment_name, stock, sold, unsold, gmv, is_pinned, position
                          FROM snapshots WHERE room_id=? AND taken_at=? ORDER BY position""",
                       (str(room), taken_at)).fetchall()
    if not rows:
        return None
    listings = [{"listing_id": r[1], "listing": r[2], "position": r[8], "pinned": bool(r[7]),
                 "stock": r[3], "sold": r[4], "unsold": r[5], "rounds": r[4] + r[5], "gmv": round(r[6], 2)}
                for r in rows]
    sold, unsold = sum(l["sold"] for l in listings), sum(l["unsold"] for l in listings)
    gmv = round(sum(l["gmv"] for l in listings), 2)
    seq = con.execute("SELECT COUNT(DISTINCT taken_at) FROM snapshots WHERE room_id=? AND taken_at<=?",
                      (str(room), taken_at)).fetchone()[0]
    prev_t = con.execute("SELECT MAX(taken_at) FROM snapshots WHERE room_id=? AND taken_at<?",
                         (str(room), taken_at)).fetchone()[0]
    if prev_t:
        p = con.execute("SELECT COALESCE(SUM(sold),0), COALESCE(SUM(unsold),0), COALESCE(SUM(gmv),0) "
                        "FROM snapshots WHERE room_id=? AND taken_at=?", (str(room), prev_t)).fetchone()
        since = {"rounds": (sold + unsold) - (p[0] + p[1]), "sold": sold - p[0], "unsold": unsold - p[1],
                 "gmv": round(gmv - p[2], 2)}
    else:   # first reading of this stream: everything so far
        since = {"rounds": sold + unsold, "sold": sold, "unsold": unsold, "gmv": gmv}
    return {"room_id": str(room), "account": account, "creator_id": str(rows[0][0]),
            "seq": seq, "as_of": unix(taken_at), "prev_as_of": unix(prev_t) if prev_t else None,
            "rounds": sold + unsold, "sold": sold, "unsold": unsold, "gmv": gmv,
            "stock": sum(l["stock"] for l in listings), "since_prev": since,
            "listings": listings, "live": not final, "final": final}


def load_outbox():
    try:
        return json.loads(OUTBOX.read_text())
    except Exception:
        return []


def post(url, key, payload):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=30, context=ssl_ctx()) as r:
        return r.status, r.read()[:200].decode(errors="replace")


def send_outbox(url, key):
    """Send every waiting reading, oldest first. Stops at the first failure and keeps the rest for next run.
    Returns (sent, left, error)."""
    import time, urllib.error
    box = load_outbox()
    sent, err = 0, None
    while box:
        batch = dict(box[0], sent_at=int(time.time()))
        try:
            code, text = post(url, key, batch)
            print(f"  sent reading of {datetime.fromtimestamp(batch['as_of'], timezone.utc):%H:%M} UTC -> HTTP {code} {text[:80]}")
            box.pop(0)
            sent += 1
        except urllib.error.HTTPError as e:
            err = f"Reps endpoint answered HTTP {e.code}."
            print(f"  ! server answered HTTP {e.code}: {e.read()[:300].decode(errors='replace')}")
            break
        except Exception as e:
            err = f"Could not reach the reps endpoint: {e}"[:300]
            print(f"  ! sending failed: {e}")
            break
    box = box[-2000:]    # safety cap (~a week of readings)
    OUTBOX.write_text(json.dumps(box))
    if box:
        print(f"  {len(box)} reading(s) waiting - will be sent next run")
    return sent, len(box), err


def push(rooms, dry):
    import os, time
    load_env()
    url, key = os.getenv("REPS_URL", ""), os.getenv("REPS_KEY", "")
    acct_arg = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--account=")), None)
    final_rooms, ended, found, auto, active, problems = set(), {}, {}, False, {}, []
    if rooms:
        accounts = {str(r): (acct_arg or DEFAULT_ACCOUNT) for r in rooms}
    else:
        auto = True
        live_accts = [a.strip() for a in os.getenv("TT_LIVE_ACCOUNTS", DEFAULT_ACCOUNT).split(",") if a.strip()]
        try:
            found, problems = discover(live_accts)
        except Exception as e:
            found, problems = {}, [(a, f"discovery crashed: {e}") for a in live_accts]
        bad_accts = {a for a, _ in problems}
        accounts = dict(found)
        accounts.update({str(r): a for r, a in rooms_from_file()})
        try:
            active = json.loads(ACTIVE_FILE.read_text())
        except Exception:
            active = {}
        now = time.time()
        for r, info in active.items():
            if r in found:
                continue
            accounts.setdefault(r, info["account"])
            if info["account"] in bad_accts and not info.get("ended_at"):
                continue          # couldn't check that account: still read the stream, but don't call it ended
            ended[r] = dict(info, ended_at=info.get("ended_at") or now)
        final_rooms = set(ended)
        rooms = list(accounts)
    if not rooms:
        print("Nothing live right now.")
        issues = {f"login:{a}" if "login" in why else f"read:{a}":
                  (login_help(a) if "login" in why else f"{a}: can't check if it's live (TikTok page not loading).")
                  for a, why in problems}
        if url and key and not dry and load_outbox():
            _, left, err = send_outbox(url, key)
            if err:
                issues["send"] = f"Sending to Abhishek's endpoint: not working. {left} reading(s) waiting, they'll go out once it works."
        if not dry:
            report_problems(issues)
        return
    try:
        status = snap(rooms, show=False, accounts=accounts)
    except Exception as e:
        status = {"ok": [], "failed": [(r, f"crashed: {e}") for r in rooms], "login_expired": False}
        print(f"! snap crashed: {e}")
    issues = {}
    for a, why in problems:
        if "login" in why:
            issues[f"login:{a}"] = login_help(a)
        else:
            issues[f"read:{a}"] = f"{a}: can't check if it's live (TikTok page not loading)."
    for a in status.get("expired_accounts", []):
        issues[f"login:{a}"] = login_help(a)
    for r, why in status["failed"]:
        a = accounts.get(str(r), DEFAULT_ACCOUNT)
        if f"login:{a}" not in issues:
            issues[f"read:{a}"] = f"{a}: live stream numbers not loading. If this keeps happening, tell Claude."
    if auto and not dry:
        new_active = {r: {"account": a} for r, a in found.items()}
        for r, a in accounts.items():          # streams of accounts we couldn't check: keep watching them
            if r in active and r not in found and r not in ended:
                new_active[r] = {"account": a}
        for r, info in ended.items():          # final read failed: keep trying for 2 h
            if r not in status["ok"] and time.time() - info["ended_at"] < FINAL_RETRY_HOURS * 3600:
                new_active[r] = info
        try:
            ACTIVE_FILE.write_text(json.dumps(new_active))
        except Exception as e:
            print(f"! could not save active streams: {e}")
    con = db()
    out = []
    for room in status["ok"]:
        rec = room_record(con, room, status["taken_at"], accounts.get(str(room)) or DEFAULT_ACCOUNT,
                          str(room) in final_rooms)
        if rec:
            out.append(rec)
            if rec["final"]:
                print(f"[{rec['account']}] stream {room} ended - final totals")
    if out:
        batch = {"as_of": unix(status["taken_at"]), "rooms": out}
        print("\nReading:", json.dumps(batch))
        if dry:
            print("(dry run - nothing sent)")
            return
        box = load_outbox()
        box.append(batch)
        OUTBOX.write_text(json.dumps(box))
    else:
        print("! Nothing new read this run.")
    if dry:
        return
    if not url or not key:
        print("! REPS_URL / REPS_KEY missing in .env - nothing sent (readings kept in outbox).")
    else:
        sent, left, err = send_outbox(url, key)
        if err:
            issues["send"] = f"Sending to Abhishek's endpoint: not working. {left} reading(s) waiting, they'll go out once it works."
    report_problems(issues)


def resend(rooms):
    """Send again every saved reading of these streams (oldest first), e.g. if the receiver lost data."""
    import os
    load_env()
    url, key = os.getenv("REPS_URL", ""), os.getenv("REPS_KEY", "")
    acct = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--account=")), None)
    con = db()
    box = load_outbox()
    n = 0
    for room in rooms:
        times = [t for (t,) in con.execute("SELECT DISTINCT taken_at FROM snapshots WHERE room_id=? ORDER BY taken_at",
                                           (str(room),))]
        for i, t in enumerate(times):
            rec = room_record(con, room, t, acct or DEFAULT_ACCOUNT, False)
            if rec:
                box.append({"as_of": unix(t), "resend": True, "rooms": [rec]})
                n += 1
    box.sort(key=lambda b: b["as_of"])
    OUTBOX.write_text(json.dumps(box))
    print(f"Queued {n} reading(s) to send again.")
    if url and key:
        send_outbox(url, key)


def report(room):
    con = db()
    rows = con.execute("""SELECT taken_at, segment_id, segment_name, stock, sold, unsold, gmv
                          FROM snapshots WHERE room_id=? ORDER BY segment_id, taken_at""", (str(room),)).fetchall()
    if not rows:
        print("Nothing saved for that room yet.")
        return
    prev = {}
    print(f"{'Time (UTC)':<20}{'Listing':<34}{'Sold':>6}{'+':>5}{'Unsold':>8}{'+':>5}{'GMV':>11}{'+':>10}")
    for t, sid, name, stock, sold, unsold, gmv in rows:
        p = prev.get(sid)
        d = (sold - p[0], unsold - p[1], gmv - p[2]) if p else ("", "", "")
        fmt = lambda x: f"{x:,.2f}" if isinstance(x, float) else str(x)
        print(f"{t:<20}{str(name)[:33]:<34}{sold:>6}{str(d[0]):>5}{unsold:>8}{str(d[1]):>5}{gmv:>11,.2f}{fmt(d[2]):>10}")
        prev[sid] = (sold, unsold, gmv)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args or args[0] not in ("login", "snap", "report", "hourly", "push", "test-alert", "live", "resend"):
        print(__doc__)
    elif args[0] == "login":
        login(args[1] if len(args) > 1 else None)
    elif args[0] == "snap":
        if len(args) < 2:
            print("Give at least one ROOM_ID, e.g. python analytics/live_tracker.py snap 7719180944850127646")
        else:
            acct = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--account=")), None)
            snap(args[1:], show="--show" in sys.argv, accounts={str(r): acct for r in args[1:]} if acct else None)
    elif args[0] == "push":
        push(args[1:], dry="--dry" in sys.argv)      # no ROOM_IDs = use analytics/data/rooms.txt
    elif args[0] == "resend":
        if len(args) < 2:
            print("Give at least one ROOM_ID, e.g. python analytics/live_tracker.py resend 7719545761322584845 --account=watsonhead")
        else:
            resend(args[1:])
    elif args[0] == "live":
        load_env()
        import os
        print(discover([a.strip() for a in os.getenv("TT_LIVE_ACCOUNTS", DEFAULT_ACCOUNT).split(",") if a.strip()],
                       show="--show" in sys.argv))
    elif args[0] == "test-alert":
        load_env()
        send_email("LIVE tracker: test", "Test email from the LIVE tracker - alerts work.")
    elif args[0] == "hourly":
        if len(args) < 2:
            print("Give at least one ROOM_ID")
        else:
            hourly(args[1:], dry="--dry" in sys.argv)
    else:
        report(args[1] if len(args) > 1 else "")
