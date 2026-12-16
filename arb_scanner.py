import csv, os
from datetime import datetime, timezone, timedelta
import requests

API_KEY = os.environ["ODDS_API_KEY"].strip()
TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

LEDGER_FILE = "sim_ledger.csv"
MAX_PER_BOOK_PER_BET_COP = 15000
BETS_PER_BLOCK = 2
MIN_MARGIN_PCT = 1.5
MAX_MARGIN_PCT = 5.0
MIN_HOURS = 1.5
MAX_HOURS = 12.0
MIN_BOOKS = 6
ROUND_STEP = 500
CO_TZ = timezone(timedelta(hours=-5))
DIV = "\u2500" * 25
URL = "https://api.the-odds-api.com/v4/sports/upcoming/odds"
PARAMS = {"apiKey": API_KEY, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal"}

FIELDNAMES = [
    "fecha_co", "bloque", "timestamp_co", "event_id", "evento", "deporte",
    "casa_1", "sel_1", "cuota_1", "stake_1_cop",
    "casa_2", "sel_2", "cuota_2", "stake_2_cop",
    "margen_pct", "ganancia_neta_cop",
    "horas_al_inicio", "num_casas", "ml_score", "estado",
    "cuota_cierre_1", "clv_pct",
]

def cop(val) -> str:
    return f"${int(round(float(val))):,}".replace(",", ".")

def sport_icon(dep: str) -> str:
    d = (dep or "").lower()
    if any(k in d for k in ("soccer", "liga", "premier", "champions", "serie a", "bundesliga", "mls", "cup", "f\u00fatbol")):
        return "\u26bd"
    if any(k in d for k in ("nba", "basket", "ncaab", "euroleague")):
        return "\U0001F3C0"
    if any(k in d for k in ("tennis", "atp", "wta")):
        return "\U0001F3BE"
    if any(k in d for k in ("nfl", "ncaaf", "football")):
        return "\U0001F3C8"
    if any(k in d for k in ("nhl", "hockey")):
        return "\U0001F3D2"
    if any(k in d for k in ("mma", "ufc", "boxing")):
        return "\U0001F94A"
    if any(k in d for k in ("mlb", "baseball")):
        return "\u26be"
    return "\U0001F3C6"

def block_tag(b: str) -> str:
    return "\U0001F7E0 MA\u00d1ANA" if b == "MANANA" else "\U0001F7E3 TARDE"

def send_telegram(text: str):
    r = requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"},
        timeout=15,
    )
    r.raise_for_status()

def read_ledger():
    if not os.path.exists(LEDGER_FILE):
        return []
    with open(LEDGER_FILE, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or "ml_score" not in reader.fieldnames:
            return []
        rows = []
        for r in reader:
            r.setdefault("cuota_cierre_1", "")
            r.setdefault("clv_pct", "")
            rows.append({k: r.get(k, "") for k in FIELDNAMES})
        return rows

def write_ledger(rows):
    with open(LEDGER_FILE, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

def update_clv_from_events(rows, events):
    ev_map = {ev["id"]: ev for ev in events}
    changed = False
    for row in rows:
        if row.get("estado") != "SIMULADA":
            continue
        ev = ev_map.get(row.get("event_id"))
        if not ev:
            continue
        sel_1 = row.get("sel_1")
        prices = []
        pinnacle_price = None
        for bm in ev.get("bookmakers", []):
            for mkt in bm.get("markets", []):
                if mkt["key"] != "h2h":
                    continue
                for out in mkt["outcomes"]:
                    if out["name"] == sel_1:
                        p = float(out["price"])
                        prices.append(p)
                        if "pinnacle" in bm["title"].lower():
                            pinnacle_price = p
        ref_odd = pinnacle_price or (sum(prices) / len(prices) if prices else None)
        if ref_odd and row.get("cuota_1"):
            c1 = float(row["cuota_1"])
            clv = round(((c1 / ref_odd) - 1.0) * 100, 2)
            row["cuota_cierre_1"] = round(ref_odd, 3)
            row["clv_pct"] = clv
            changed = True
    return changed

def settle_closed_bets(rows, now_co):
    changed = False
    acc_profit = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in rows)
    for idx, row in enumerate(rows, 1):
        if row.get("estado") != "SIMULADA":
            continue
        try:
            ts = datetime.strptime(row["timestamp_co"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CO_TZ)
            hrs = float(row.get("horas_al_inicio", 0))
            if now_co >= ts + timedelta(hours=hrs + 3.0):
                row["estado"] = "CERRADA"
                changed = True
                inv = int(float(row.get("stake_1_cop", 0))) + int(float(row.get("stake_2_cop", 0)))
                prof = int(float(row.get("ganancia_neta_cop", 0)))
                dep = row.get("deporte", "Deporte")
                roi = (acc_profit / 60000) * 100
                clv_txt = f"{row['clv_pct']}%" if row.get("clv_pct") != "" else "N/A"
                send_telegram(
                    f"\u2705 <b>APUESTA CERRADA</b> \u00b7 #{idx:03d}\n{DIV}\n"
                    f"{sport_icon(dep)} <b>{row.get('evento')}</b>\n"
                    f"<i>{dep}</i> \u00b7 {block_tag(row.get('bloque', ''))}\n\n"
                    f"<pre>{'Inversi\u00f3n:':<12}{cop(inv):>12}\n"
                    f"{'Ganancia:':<12}{'+' + cop(prof):>12}\n"
                    f"{'CLV Cierre:':<12}{clv_txt:>12}</pre>\n\n"
                    f"\U0001F4C8 Banca: <b>{cop(60000 + acc_profit)}</b> (<b>+{roi:.2f}%</b>)\n"
                    f"<blockquote>\u2705 Capital y ganancia liberados</blockquote>"
                )
        except Exception as e:
            print(f"[SETTLE ERR] {e}")
    return changed

def round_cop(val: float) -> int:
    return max(ROUND_STEP, int(round(val / ROUND_STEP) * ROUND_STEP))

def main():
    now_co = datetime.now(CO_TZ)
    today_str = now_co.strftime("%Y-%m-%d")
    now_str = now_co.strftime("%Y-%m-%d %H:%M:%S")
    current_block = "MANANA" if now_co.hour < 12 else "TARDE"

    rows = read_ledger()
    settled_changed = settle_closed_bets(rows, now_co)

    resp = requests.get(URL, params=PARAMS, timeout=20)
    resp.raise_for_status()
    events = resp.json()
    remaining = resp.headers.get("x-requests-remaining", "?")

    clv_changed = update_clv_from_events(rows, events)

    seen_events = {r["event_id"] for r in rows}
    acc_profit = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in rows)
    block_count = sum(1 for r in rows if r.get("fecha_co") == today_str and r.get("bloque") == current_block)
    slots_left = BETS_PER_BLOCK - block_count

    if slots_left <= 0:
        if settled_changed or clv_changed:
            write_ledger(rows)
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            send_telegram(
                f"\U0001F7E1 <b>L\u00cdMITE DE BLOQUE</b>\n{DIV}\n"
                f"Bloque {block_tag(current_block)} completo (<b>{BETS_PER_BLOCK}/{BETS_PER_BLOCK}</b>).\n"
                f"<blockquote>\U0001F3E6 Acumulado: +{cop(acc_profit)}</blockquote>"
            )
        return

    candidates = []
    now_utc = datetime.now(timezone.utc)

    for ev in events:
        ev_id = ev["id"]
        if ev_id in seen_events:
            continue
        bookmakers = ev.get("bookmakers", [])
        num_books = len(bookmakers)
        if num_books < MIN_BOOKS:
            continue

        try:
            commence = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            hours_to_start = round((commence - now_utc).total_seconds() / 3600, 2)
        except Exception:
            continue

        if not (MIN_HOURS <= hours_to_start <= MAX_HOURS):
            continue

        best = {}
        for bm in bookmakers:
            for mkt in bm.get("markets", []):
                if mkt["key"] != "h2h" or len(mkt["outcomes"]) != 2:
                    continue
                for out in mkt["outcomes"]:
                    name, price = out["name"], float(out["price"])
                    if name not in best or price > best[name]["price"]:
                        best[name] = {"price": price, "book": bm["title"]}
        if len(best) != 2:
            continue
        (s1, d1), (s2, d2) = list(best.items())
        if d1["book"] == d2["book"]:
            continue
        inv_sum = (1 / d1["price"]) + (1 / d2["price"])
        if inv_sum >= 1.0:
            continue
        margin_pct = ((1 / inv_sum) - 1) * 100
        if not (MIN_MARGIN_PCT <= margin_pct <= MAX_MARGIN_PCT):
            continue

        p1, p2 = (1 / d1["price"]) / inv_sum, (1 / d2["price"]) / inv_sum
        max_total = min(MAX_PER_BOOK_PER_BET_COP / p1, MAX_PER_BOOK_PER_BET_COP / p2)
        stake1, stake2 = round_cop(max_total * p1), round_cop(max_total * p2)
        net_profit = int(min(stake1 * d1["price"], stake2 * d2["price"]) - (stake1 + stake2))
        if net_profit <= 0:
            continue

        time_factor = 1.25 if 3.0 <= hours_to_start <= 10.0 else 1.0
        ml_score = round(margin_pct * time_factor * min(num_books / 10.0, 1.50), 3)

        candidates.append({
            "fecha_co": today_str, "bloque": current_block, "timestamp_co": now_str,
            "event_id": ev_id, "evento": f"{ev['home_team']} vs {ev['away_team']}",
            "deporte": ev.get("sport_title", "Deporte"),
            "casa_1": d1["book"], "sel_1": s1, "cuota_1": d1["price"], "stake_1_cop": stake1,
            "casa_2": d2["book"], "sel_2": s2, "cuota_2": d2["price"], "stake_2_cop": stake2,
            "margen_pct": round(margin_pct, 2), "ganancia_neta_cop": net_profit,
            "horas_al_inicio": hours_to_start, "num_casas": num_books,
            "ml_score": ml_score, "estado": "SIMULADA",
            "cuota_cierre_1": d1["price"], "clv_pct": 0.0,
        })

    candidates.sort(key=lambda x: x["ml_score"], reverse=True)
    selected = candidates[:slots_left]

    for idx, row in enumerate(selected, start=block_count + 1):
        rows.append(row)
        bet_num = len(rows)
        acc_profit += row["ganancia_neta_cop"]
        inv = row["stake_1_cop"] + row["stake_2_cop"]
        dep = row["deporte"]
        send_telegram(
            f"\U0001F3AF <b>ARBITRAJE #{bet_num:03d}</b> \u00b7 {block_tag(current_block)} {idx}/{BETS_PER_BLOCK}\n{DIV}\n"
            f"{sport_icon(dep)} <b>{row['evento']}</b>\n"
            f"<i>{dep}</i> \u00b7 \u23f1\ufe0f en {row['horas_al_inicio']}h\n\n"
            f"<b>Ejecuci\u00f3n</b>\n"
            f"1\ufe0f\u20e3 <b>{row['casa_1']}</b> ({row['sel_1']})\n"
            f"   @ <code>{row['cuota_1']}</code> \u2192 <code>{cop(row['stake_1_cop'])}</code>\n"
            f"2\ufe0f\u20e3 <b>{row['casa_2']}</b> ({row['sel_2']})\n"
            f"   @ <code>{row['cuota_2']}</code> \u2192 <code>{cop(row['stake_2_cop'])}</code>\n\n"
            f"<pre>{'Inversi\u00f3n:':<12}{cop(inv):>12}\n"
            f"{'Ganancia:':<12}{'+' + cop(row['ganancia_neta_cop']):>12}\n"
            f"{'Acumulado:':<12}{'+' + cop(acc_profit):>12}</pre>\n\n"
            f"\u00b7 Margen: <b>{row['margen_pct']}%</b> \u26a1 | Score: <b>{row['ml_score']}</b> \U0001F3AF\n"
            f"\u00b7 Casas: <b>{row['num_casas']}</b> \U0001F3E6 | API: {remaining} \U0001F50B\n"
            f"<blockquote>\U0001F504 V4 Zona Segura (1.5\u20135.0%) \u00b7 CLV activo</blockquote>"
        )

    if selected or settled_changed or clv_changed:
        write_ledger(rows)

if __name__ == "__main__":
    main()
