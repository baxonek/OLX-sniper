#!/usr/bin/env python3
"""
OLX Sniper — skanuje ogłoszenia OLX, uczy się cen rynkowych i wysyła
powiadomienie na telefon, gdy pojawi się oferta wyraźnie poniżej rynku.

Tylko biblioteka standardowa Pythona (działa na PC i w Termuxie na Androidzie).

Użycie:
  python olx_sniper.py            # pętla + panel na http://localhost:8080
  python olx_sniper.py raz        # jeden przebieg i koniec
  python olx_sniper.py raport     # ceny rynkowe z bazy
  python olx_sniper.py test       # wysyła testowe powiadomienie
  python olx_sniper.py cloud      # jeden przebieg w GitHub Actions + docs/index.html
"""
import json
import os
import sqlite3
import threading
import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(DIR, "config.json")
DB_PATH = os.path.join(DIR, "olx_ceny.db")
API = "https://www.olx.pl/api/v1/offers/"
UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36")

# Ogłoszenie, które zniknęło w ciągu tylu dni od pojawienia się,
# liczymy jako "prawdopodobnie sprzedane".
SOLD_WITHIN_DAYS = 14
MIN_SOLD_FOR_REF = 5      # od ilu sprzedanych liczymy medianę ze sprzedanych
MIN_ACTIVE_FOR_REF = 8    # minimum ofert, żeby w ogóle alarmować
GONE_CHECKS_PER_RUN = 25  # ile starych ofert sprawdzić na przebieg


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


CFG_LOCK = threading.Lock()
SCAN_NOW = threading.Event()


def load_config():
    with CFG_LOCK, open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def save_config(cfg):
    with CFG_LOCK:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


# ---------- baza ----------
def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""CREATE TABLE IF NOT EXISTS offers(
        id INTEGER, search TEXT, title TEXT, price REAL, url TEXT,
        first_seen REAL, last_seen REAL, gone_at REAL,
        PRIMARY KEY(id, search))""")
    con.execute("""CREATE TABLE IF NOT EXISTS seeded(search TEXT PRIMARY KEY)""")
    con.execute("""CREATE TABLE IF NOT EXISTS alerts(
        ts REAL, search TEXT, kind TEXT, title TEXT, price REAL, ref REAL, url TEXT)""")
    return con


# ---------- OLX ----------
def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_offer(o):
    price = None
    for p in o.get("params", []):
        if p.get("key") == "price":
            v = p.get("value") or {}
            if v.get("currency", "PLN") == "PLN" and v.get("value"):
                price = float(v["value"])
    return {"id": int(o["id"]), "title": o.get("title", ""), "url": o.get("url", ""), "price": price}


def fetch_offers(s, pages=2):
    out = []
    for page in range(pages):
        q = {"offset": page * 50, "limit": 50, "query": s["query"],
             "sort_by": "created_at:desc", "currency": "PLN"}
        if s.get("category_id"):
            q["category_id"] = s["category_id"]
        if s.get("min_price"):
            q["filter_float_price:from"] = s["min_price"]
        if s.get("max_price"):
            q["filter_float_price:to"] = s["max_price"]
        data = http_get(API + "?" + urllib.parse.urlencode(q))
        items = data.get("data", [])
        out += [parse_offer(o) for o in items]
        if len(items) < 50:
            break
        time.sleep(1.5)
    return out


def offer_is_gone(offer_id):
    """True gdy ogłoszenie zostało usunięte/zakończone."""
    try:
        data = http_get(f"{API}{offer_id}/")
        status = (data.get("data") or {}).get("status")
        return status not in (None, "active")
    except urllib.error.HTTPError as e:
        return e.code in (404, 410)
    except Exception:
        return False


# ---------- filtry i ceny ----------
def accepted(s, o):
    if o["price"] is None:
        return False
    t = o["title"].lower()
    bad = s.get("exclude_words", []) + ["kupię", "kupie", "zamienię", "zamienie", "zamiana"]
    if any(w.lower() in t for w in bad):
        return False
    must = s.get("must_contain", [])
    if must and not all(w.lower() in t for w in must):
        return False
    if s.get("min_price") and o["price"] < s["min_price"]:
        return False
    if s.get("max_price") and o["price"] > s["max_price"]:
        return False
    return True


def reference_price(con, name):
    """Zwraca (cena_odniesienia, źródło, liczba_sprzedanych, liczba_aktywnych)."""
    sold = [r[0] for r in con.execute(
        "SELECT price FROM offers WHERE search=? AND gone_at IS NOT NULL "
        "AND gone_at-first_seen < ?", (name, SOLD_WITHIN_DAYS * 86400))]
    active = [r[0] for r in con.execute(
        "SELECT price FROM offers WHERE search=? AND gone_at IS NULL", (name,))]
    if len(sold) >= MIN_SOLD_FOR_REF:
        return statistics.median(sold), "sprzedane", len(sold), len(active)
    if len(active) >= MIN_ACTIVE_FOR_REF:
        return statistics.median(active), "aktywne", len(sold), len(active)
    return None, None, len(sold), len(active)


# ---------- powiadomienia ----------
def post(url, body, headers):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    urllib.request.urlopen(req, timeout=15).read()


def notify(cfg, title, text, link=None):
    sent = False
    topic = cfg.get("ntfy_topic")
    if topic:
        payload = {"topic": topic, "title": title, "message": text,
                   "tags": ["moneybag"], "priority": 4}
        if link:
            payload["click"] = link
        try:
            post("https://ntfy.sh/", json.dumps(payload).encode("utf-8"),
                 {"Content-Type": "application/json"})
            sent = True
        except Exception as e:
            log(f"ntfy błąd: {e}")
    hook = cfg.get("discord_webhook")
    if hook:
        payload = {"embeds": [{"title": title[:250], "description": text[:3500],
                               "url": link, "color": 0x00A05A}]}
        try:
            post(hook, json.dumps(payload).encode("utf-8"),
                 {"Content-Type": "application/json", "User-Agent": UA})
            sent = True
        except Exception as e:
            log(f"Discord błąd: {e}")
    if not sent:
        log(f"(brak kanału powiadomień) {title} | {text}")


# ---------- jeden przebieg ----------
def run_search(con, cfg, s, fetch=fetch_offers, gone=offer_is_gone):
    name = s["name"]
    now = time.time()
    offers = [o for o in fetch(s) if accepted(s, o)]
    seeded = con.execute("SELECT 1 FROM seeded WHERE search=?", (name,)).fetchone() is not None
    ref, src, n_sold, n_act = reference_price(con, name)
    pct = s.get("alert_below_pct", 0.8)
    new_count, alerts = 0, 0

    for o in offers:
        row = con.execute("SELECT price FROM offers WHERE id=? AND search=?", (o["id"], name)).fetchone()
        if row is None:
            new_count += 1
            con.execute("INSERT INTO offers VALUES(?,?,?,?,?,?,?,NULL)",
                        (o["id"], name, o["title"], o["price"], o["url"], now, now))
            if seeded and ref and o["price"] <= ref * pct:
                below = round((1 - o["price"] / ref) * 100)
                notify(cfg, f"🔥 {name}: {o['price']:.0f} zł (-{below}%)",
                       f"{o['title']}\nCena: {o['price']:.0f} zł\n"
                       f"Rynek ({src}): {ref:.0f} zł\nKupuj do 75%: {ref*0.75:.0f} zł\n{o['url']}",
                       o["url"])
                con.execute("INSERT INTO alerts VALUES(?,?,?,?,?,?,?)",
                            (now, name, "nowa", o["title"], o["price"], ref, o["url"]))
                alerts += 1
        else:
            if row[0] != o["price"]:
                # obniżka ceny istniejącej oferty też może być okazją
                if seeded and ref and o["price"] <= ref * pct < row[0]:
                    notify(cfg, f"📉 {name}: obniżka do {o['price']:.0f} zł",
                           f"{o['title']}\nByło: {row[0]:.0f} zł → {o['price']:.0f} zł\n"
                           f"Rynek: {ref:.0f} zł\n{o['url']}", o["url"])
                    con.execute("INSERT INTO alerts VALUES(?,?,?,?,?,?,?)",
                                (now, name, "obniżka", o["title"], o["price"], ref, o["url"]))
                    alerts += 1
            con.execute("UPDATE offers SET last_seen=?, price=?, gone_at=NULL WHERE id=? AND search=?",
                        (now, o["price"], o["id"], name))

    # sprawdź, które stare oferty zniknęły (= prawdopodobnie sprzedane)
    seen_ids = {o["id"] for o in offers}
    stale = [r[0] for r in con.execute(
        "SELECT id FROM offers WHERE search=? AND gone_at IS NULL AND last_seen<? "
        "ORDER BY last_seen LIMIT ?", (name, now, GONE_CHECKS_PER_RUN))
        if r[0] not in seen_ids]
    gone_n = 0
    for oid in stale:
        if gone(oid):
            con.execute("UPDATE offers SET gone_at=? WHERE id=? AND search=?", (now, oid, name))
            gone_n += 1
        time.sleep(0.8 if gone is offer_is_gone else 0)

    if not seeded:
        con.execute("INSERT INTO seeded VALUES(?)", (name,))
    con.commit()
    ref_txt = f"{ref:.0f} zł ({src})" if ref else "za mało danych"
    log(f"{name}: {len(offers)} ofert, {new_count} nowych, {gone_n} zniknęło, "
        f"rynek {ref_txt}, alerty: {alerts}")


def run_once(cfg, con):
    for s in cfg["searches"]:
        try:
            run_search(con, cfg, s)
        except urllib.error.HTTPError as e:
            log(f"{s['name']}: OLX zwrócił {e.code} — spróbuję w następnym przebiegu")
        except Exception as e:
            log(f"{s['name']}: błąd {e}")
        time.sleep(2)


def report(con, cfg):
    print(f"{'Wyszukiwanie':28} {'Rynek':>10} {'Źródło':>10} {'Sprzed.':>8} {'Aktywne':>8} {'Kupuj do':>9}")
    for s in cfg["searches"]:
        ref, src, ns, na = reference_price(con, s["name"])
        r = f"{ref:.0f} zł" if ref else "—"
        k = f"{ref*0.75:.0f} zł" if ref else "—"
        print(f"{s['name'][:28]:28} {r:>10} {src or '—':>10} {ns:>8} {na:>8} {k:>9}")


# ---------- panel w przeglądarce telefonu ----------
STATUS = {"last": None}

CSS = """
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;background:#0e1116;color:#eef1f5;font:16px/1.5 system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:16px}
h1{font-size:26px;margin:4px 0}h2{font-size:19px;margin:26px 0 10px}
.mute{color:#9aa3b2;font-size:14px}
.card{background:#161b23;border-radius:14px;padding:14px;margin:10px 0}
.row{display:flex;justify-content:space-between;gap:10px;align-items:baseline}
.big{font-size:24px;font-weight:800;white-space:nowrap}
.tag{font-size:13px;padding:2px 8px;border-radius:10px;background:#262c36;white-space:nowrap}
.deal{border-left:6px solid #00a05a}.deal.drop{border-left-color:#ffb400}
a{color:#7fb0ff}
input,select,button{font:inherit;font-size:16px;width:100%;min-height:44px;margin:4px 0;padding:8px 10px;
border-radius:10px;border:2px solid #262c36;background:#0e1116;color:#eef1f5}
button{background:#0a5cff;border:0;font-weight:700}
button.del{background:transparent;border:2px solid #e6261f;color:#ff8a85;width:auto;min-height:36px;padding:4px 12px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:0 10px}.full{grid-column:1/-1}
label{font-size:14px;color:#9aa3b2}
"""


def fmt_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%d.%m %H:%M") if ts else "—"


def render_panel(static=False):
    cfg = load_config()
    con = db()
    e = html.escape
    out = [f"<!DOCTYPE html><html lang=pl><head><meta charset=utf-8>"
           f"<meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<meta http-equiv=refresh content=120><title>OLX Sniper</title><style>{CSS}</style></head><body><main>"
           f"<h1>OLX Sniper</h1><div class=mute>Ostatni skan: {fmt_ts(STATUS['last'])} · "
           f"co {e(str(cfg.get('interval_min', 10)))} min</div>"
           + ("" if static else "<form method=post action=/skanuj><button>Skanuj teraz</button></form>")]

    out.append("<h2>Ceny rynkowe</h2>")
    for s in cfg["searches"]:
        ref, src, ns, na = reference_price(con, s["name"])
        refs = f"{ref:.0f} zł" if ref else "zbieram dane"
        buy = f"kupuj do {ref*0.75:.0f} zł" if ref else ""
        out.append(f"<div class=card><div class=row><b>{e(s['name'])}</b><span class=big>{refs}</span></div>"
                   f"<div class=row><span class=mute>{ns} sprzedanych · {na} aktywnych · "
                   f"{'mediana ze sprzedanych' if src == 'sprzedane' else 'mediana z aktywnych' if src else ''}</span>"
                   f"<span class=tag>{buy}</span></div>"
                   f"<div class=row><span class=mute>„{e(s['query'])}” · alarm ≤ {round(s.get('alert_below_pct', .8)*100)}% rynku</span>"
                   + ("" if static else f"<form method=post action=/usun><input type=hidden name=name value=\"{e(s['name'])}\">"
                   f"<button class=del>Usuń</button></form>") + "</div></div>")

    out.append("<h2>Ostatnie okazje</h2>")
    rows = con.execute("SELECT ts,search,kind,title,price,ref,url FROM alerts ORDER BY ts DESC LIMIT 30").fetchall()
    if not rows:
        out.append("<div class='card mute'>Jeszcze nic. Alerty pojawią się, gdy baza pozna ceny (zwykle po kilku przebiegach).</div>")
    for ts, se, kind, title, price, ref, url in rows:
        below = round((1 - price / ref) * 100) if ref else 0
        out.append(f"<div class='card deal{' drop' if kind == 'obniżka' else ''}'>"
                   f"<div class=row><b>{price:.0f} zł</b><span class=tag>-{below}% · {e(kind)}</span></div>"
                   f"<div><a href=\"{e(url)}\">{e(title)}</a></div>"
                   f"<div class=mute>{e(se)} · rynek {ref:.0f} zł · {fmt_ts(ts)}</div></div>")

    if static:
        out.append("<h2>Wyszukiwania</h2><div class='card mute'>Edytuj plik config.json w repozytorium "
                   "(aplikacja GitHub lub github.com). Zmiany działają od następnego skanu.</div>")
    else:
        out.append("""<h2>Dodaj wyszukiwanie</h2><form method=post action=/dodaj class='card grid'>
<label class=full>Nazwa<input name=name required placeholder="RX 6600 8GB"></label>
<label class=full>Fraza na OLX<input name=query required placeholder="rx 6600"></label>
<label class=full>Tytuł musi zawierać (po przecinku)<input name=must placeholder="6600"></label>
<label class=full>Odrzuć słowa (po przecinku)<input name=exclude value="uszkodz, na części, laptop"></label>
<label>Cena od<input name=min type=number inputmode=numeric></label>
<label>Cena do<input name=max type=number inputmode=numeric></label>
<label class=full>Alarm gdy cena ≤<select name=pct><option value=0.85>85% rynku</option>
<option value=0.8 selected>80% rynku</option><option value=0.75>75% rynku</option><option value=0.7>70% rynku</option></select></label>
<button class=full>Dodaj</button></form>""")
    out.append("</main></body></html>")
    con.close()
    return "".join(out)


class Panel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/":
            return self._send(404)
        self._send(200, render_panel().encode("utf-8"), {"Content-Type": "text/html; charset=utf-8"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        f = {k: v[0].strip() for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8")).items()}
        cfg = load_config()
        if self.path == "/dodaj" and f.get("name") and f.get("query"):
            split = lambda x: [w.strip() for w in f.get(x, "").split(",") if w.strip()]
            cfg["searches"] = [s for s in cfg["searches"] if s["name"] != f["name"]]
            item = {"name": f["name"][:60], "query": f["query"][:100], "must_contain": split("must"),
                    "exclude_words": split("exclude"), "alert_below_pct": float(f.get("pct", 0.8))}
            for k, key in (("min", "min_price"), ("max", "max_price")):
                if f.get(k, "").isdigit():
                    item[key] = int(f[k])
            cfg["searches"].append(item)
            save_config(cfg)
            SCAN_NOW.set()
        elif self.path == "/usun" and f.get("name"):
            cfg["searches"] = [s for s in cfg["searches"] if s["name"] != f["name"]]
            save_config(cfg)
        elif self.path == "/skanuj":
            SCAN_NOW.set()
        self._send(303, headers={"Location": "/"})


def start_panel(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Panel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    cfg = load_config()
    con = db()
    mode = sys.argv[1] if len(sys.argv) > 1 else "loop"
    if mode == "test":
        notify(cfg, "OLX Sniper działa ✅", "Testowe powiadomienie. Wszystko skonfigurowane.")
        return
    if mode == "raport":
        report(con, cfg)
        return
    if mode == "raz":
        run_once(cfg, con)
        return
    if mode == "cloud":
        # GitHub Actions: jeden przebieg + statyczny panel w docs/index.html
        cfg["ntfy_topic"] = os.environ.get("NTFY_TOPIC") or cfg.get("ntfy_topic")
        cfg["discord_webhook"] = os.environ.get("DISCORD_WEBHOOK") or cfg.get("discord_webhook")
        run_once(cfg, con)
        cutoff = time.time() - 60 * 86400
        con.execute("DELETE FROM offers WHERE last_seen < ?", (cutoff,))
        con.execute("DELETE FROM alerts WHERE ts < ?", (cutoff,))
        con.commit()
        STATUS["last"] = time.time()
        os.makedirs(os.path.join(DIR, "docs"), exist_ok=True)
        with open(os.path.join(DIR, "docs", "index.html"), "w", encoding="utf-8") as f:
            f.write(render_panel(static=True))
        return
    port = int(cfg.get("panel_port", 8080))
    start_panel(port)
    log(f"Panel: otwórz w przeglądarce telefonu http://localhost:{port}")
    log("Pierwszy przebieg każdego wyszukiwania tylko zbiera dane (bez alertów).")
    while True:
        cfg = load_config()
        run_once(cfg, con)
        STATUS["last"] = time.time()
        interval = max(5, int(cfg.get("interval_min", 10)))
        SCAN_NOW.wait(interval * 60)
        SCAN_NOW.clear()


if __name__ == "__main__":
    main()
