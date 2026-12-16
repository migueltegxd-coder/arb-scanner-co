"""Ejecuta arb_scanner.main() SIN modificar su logica y guarda una copia compacta
del payload h2h que ya descargo (0 creditos extra) para la app y las estrategias."""
import json, os, sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import requests

_captured = {}
_orig_get = requests.get


def _spy_get(url, *args, **kwargs):
    resp = _orig_get(url, *args, **kwargs)
    if "the-odds-api.com" in str(url) and str(url).endswith("/odds"):
        _captured["resp"] = resp
    return resp


requests.get = _spy_get

import arb_scanner  # noqa: E402  (se importa despues del espia a proposito)


def _write_snapshot():
    resp = _captured.get("resp")
    if resp is None or not resp.ok:
        return
    events = []
    for ev in resp.json():
        books, lu = {}, ""
        for bm in ev.get("bookmakers", []):
            for mkt in bm.get("markets", []):
                if mkt.get("key") == "h2h":
                    books[bm["title"]] = {o["name"]: float(o["price"]) for o in mkt.get("outcomes", [])}
                    lu = max(lu, mkt.get("last_update") or bm.get("last_update") or "")
        events.append({
            "id": ev["id"], "sport": ev.get("sport_title", ""), "sport_key": ev.get("sport_key", ""),
            "home": ev.get("home_team", ""), "away": ev.get("away_team", ""),
            "commence": ev.get("commence_time", ""), "last_update": lu or None, "books": books,
        })
    snap = {
        "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "remaining": resp.headers.get("x-requests-remaining"),
        "used": resp.headers.get("x-requests-used"),
        "events": events,
    }
    with open(os.path.join(ROOT, "odds_snapshot.json"), "w", encoding="utf-8") as f:
        json.dump(snap, f, separators=(",", ":"), ensure_ascii=False)


try:
    arb_scanner.main()
finally:
    try:
        _write_snapshot()
    except Exception as e:  # nunca romper el escaneo por el snapshot
        print(f"[SNAPSHOT ERR] {e}")
