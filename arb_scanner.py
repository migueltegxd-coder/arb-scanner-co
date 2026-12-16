import csv, os
from datetime import datetime, timezone, timedelta
import requests

API_KEY = os.environ["ODDS_API_KEY"].strip()
TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

LEDGER_FILE = "sim_ledger.csv"
MAX_PER_BOOK_PER_BET_COP = 15000
BETS_PER_BLOCK = 2
MIN_MARGIN_PCT = 1.0
ROUND_STEP = 500
CO_TZ = timezone(timedelta(hours=-5))
URL = "https://api.the-odds-api.com/v4/sports/upcoming/odds"
PARAMS = {"apiKey": API_KEY, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal"}

FIELDNAMES = [
    "fecha_co", "bloque", "timestamp_co", "event_id", "evento", "deporte",
    "casa_1", "sel_1", "cuota_1", "stake_1_cop",
    "casa_2", "sel_2", "cuota_2", "stake_2_cop",
    "margen_pct", "ganancia_neta_cop",
    "horas_al_inicio", "num_casas", "ml_score", "estado",
]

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
        return list(reader)

def write_ledger(rows):
    with open(LEDGER_FILE, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

def settle_closed_bets(rows, now_co):
    changed = False
    for row in rows:
        if row.get("estado") != "SIMULADA":
            continue
        try:
            ts = datetime.strptime(row["timestamp_co"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=CO_TZ)
            hrs = float(row.get("horas_al_inicio", 0))
            close_time = ts + timedelta(hours=hrs + 3.0)
            if now_co >= close_time:
                row["estado"] = "CERRADA"
                changed = True
                profit = int(float(row.get("ganancia_neta_cop", 0)))
                send_telegram(
                    f"\U0001F3C1 <b>[APUESTA CERRADA | {row.get('bloque')}]</b>\n"
                    f"\U0001F3DF <b>{row.get('evento')}</b>\n"
                    f"\u2705 Estado: <b>LIQUIDADA</b>\n"
                    f"\U0001F4B5 Ganancia liberada: <b>+${profit:,} COP</b>"
                )
        except Exception as e:
            print(f"[SETTLE ERR] {e}")
    if changed:
        write_ledger(rows)
    return rows

def round_cop(val: float) -> int:
    return max(ROUND_STEP, int(round(val / ROUND_STEP) * ROUND_STEP))

def main():
    now_co = datetime.now(CO_TZ)
    today_str = now_co.strftime("%Y-%m-%d")
    now_str = now_co.strftime("%Y-%m-%d %H:%M:%S")
    current_block = "MANANA" if now_co.hour < 12 else "TARDE"

    rows = settle_closed_bets(read_ledger(), now_co)
    seen_events = {r["event_id"] for r in rows}
    acc_profit = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in rows)
    block_count = sum(1 for r in rows if r.get("fecha_co") == today_str and r.get("bloque") == current_block)
    slots_left = BETS_PER_BLOCK - block_count

    if slots_left <= 0:
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            send_telegram(
                f"\u2139\ufe0f <b>[CUPO COMPLETO - {current_block}]</b>\n"
                f"Ya se ejecutaron {BETS_PER_BLOCK}/{BETS_PER_BLOCK} apuestas en este bloque.\n"
                f"\U0001F3E6 Acumulado: <b>+${acc_profit:,} COP</b>"
            )
        return

    resp = requests.get(URL, params=PARAMS, timeout=20)
    resp.raise_for_status()
    events = resp.json()
    remaining = resp.headers.get("x-requests-remaining", "?")

    candidates = []
    now_utc = datetime.now(timezone.utc)

    for ev in events:
        ev_id = ev["id"]
        if ev_id in seen_events:
            continue
        bookmakers = ev.get("bookmakers", [])
        num_books = len(bookmakers)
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
        if margin_pct < MIN_MARGIN_PCT:
            continue

        p1, p2 = (1 / d1["price"]) / inv_sum, (1 / d2["price"]) / inv_sum
        max_total = min(MAX_PER_BOOK_PER_BET_COP / p1, MAX_PER_BOOK_PER_BET_COP / p2)
        stake1, stake2 = round_cop(max_total * p1), round_cop(max_total * p2)
        net_profit = int(min(stake1 * d1["price"], stake2 * d2["price"]) - (stake1 + stake2))
        if net_profit <= 0:
            continue

        try:
            commence = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            hours_to_start = round(max((commence - now_utc).total_seconds() / 3600, 0.0), 2)
        except Exception:
            hours_to_start = 12.0

        time_factor = 1.25 if 1.0 <= hours_to_start <= 24.0 else 0.90
        ml_score = round(margin_pct * time_factor * min(num_books / 10.0, 1.50), 3)

        candidates.append({
            "fecha_co": today_str, "bloque": current_block, "timestamp_co": now_str,
            "event_id": ev_id, "evento": f"{ev['home_team']} vs {ev['away_team']}",
            "deporte": ev.get("sport_title", ""),
            "casa_1": d1["book"], "sel_1": s1, "cuota_1": d1["price"], "stake_1_cop": stake1,
            "casa_2": d2["book"], "sel_2": s2, "cuota_2": d2["price"], "stake_2_cop": stake2,
            "margen_pct": round(margin_pct, 2), "ganancia_neta_cop": net_profit,
            "horas_al_inicio": hours_to_start, "num_casas": num_books,
            "ml_score": ml_score, "estado": "SIMULADA",
        })

    candidates.sort(key=lambda x: x["ml_score"], reverse=True)
    selected = candidates[:slots_left]

    for idx, row in enumerate(selected, start=block_count + 1):
        rows.append(row)
        acc_profit += row["ganancia_neta_cop"]
        send_telegram(
            f"\U0001F916 <b>[SIMULACI\u00d3N ML | {current_block} {idx}/{BETS_PER_BLOCK}]</b>\n"
            f"\U0001F3DF <b>{row['evento']}</b> ({row['deporte']})\n\n"
            f"1\ufe0f\u20e3 <b>{row['casa_1']}</b> ({row['sel_1']}) @ <b>{row['cuota_1']}</b> \u2192 ${row['stake_1_cop']:,} COP\n"
            f"2\ufe0f\u20e3 <b>{row['casa_2']}</b> ({row['sel_2']}) @ <b>{row['cuota_2']}</b> \u2192 ${row['stake_2_cop']:,} COP\n\n"
            f"\U0001F9E0 ML Score: <b>{row['ml_score']}</b> | Margen: <b>{row['margen_pct']}%</b>\n"
            f"\u23f1 Inicia en: {row['horas_al_inicio']}h | Casas: {row['num_casas']}\n"
            f"\U0001F4B5 Ganancia neta sim: <b>+${row['ganancia_neta_cop']:,} COP</b>\n"
            f"\U0001F3E6 Acumulado total: <b>+${acc_profit:,} COP</b>\n"
            f"\U0001F50B Cr\u00e9ditos API: {remaining}"
        )

    if selected:
        write_ledger(rows)

if __name__ == "__main__":
    main()
