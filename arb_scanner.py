import csv
import os
from datetime import datetime, timezone
import requests

API_KEY = os.environ["ODDS_API_KEY"].strip()
TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

LEDGER_FILE = "sim_ledger.csv"
MAX_PER_BOOK_COP = 30000
MIN_MARGIN_PCT = 1.5
ROUND_STEP = 500

URL = "https://api.the-odds-api.com/v4/sports/upcoming/odds"
PARAMS = {
    "apiKey": API_KEY,
    "regions": "eu",
    "markets": "h2h",
    "oddsFormat": "decimal",
}


def send_telegram(text: str):
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"},
        timeout=15,
    )
    print(f"[TELEGRAM] HTTP {r.status_code} | Respuesta: {r.text}")
    r.raise_for_status()


def load_seen_events():
    if not os.path.exists(LEDGER_FILE):
        return set(), 0
    seen = set()
    total_profit = 0
    with open(LEDGER_FILE, mode="r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            seen.add(row["event_id"])
            total_profit += int(float(row["ganancia_neta_cop"]))
    return seen, total_profit


def append_ledger(row: dict):
    file_exists = os.path.exists(LEDGER_FILE)
    fieldnames = [
        "timestamp_utc", "event_id", "evento", "deporte",
        "casa_1", "sel_1", "cuota_1", "stake_1_cop",
        "casa_2", "sel_2", "cuota_2", "stake_2_cop",
        "margen_pct", "ganancia_neta_cop", "estado",
    ]
    with open(LEDGER_FILE, mode="a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def round_cop(val: float) -> int:
    return max(ROUND_STEP, int(round(val / ROUND_STEP) * ROUND_STEP))


def main():
    print(f"[INFO] Evento GitHub: {os.environ.get('GITHUB_EVENT_NAME')}")
    print(f"[INFO] Chat ID configurado: {TG_CHAT_ID} (largo token: {len(TG_TOKEN)})")

    resp = requests.get(URL, params=PARAMS, timeout=20)
    print(f"[ODDS API] HTTP {resp.status_code} | Créditos restantes: {resp.headers.get('x-requests-remaining', '?')}")
    resp.raise_for_status()
    events = resp.json()
    remaining = resp.headers.get("x-requests-remaining", "?")
    print(f"[INFO] Eventos recibidos: {len(events)}")

    seen_events, acc_profit = load_seen_events()
    found_new = 0
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    for ev in events:
        ev_id = ev["id"]
        if ev_id in seen_events:
            continue

        best = {}
        for bm in ev.get("bookmakers", []):
            bm_name = bm["title"]
            for mkt in bm.get("markets", []):
                if mkt["key"] != "h2h" or len(mkt["outcomes"]) != 2:
                    continue
                for out in mkt["outcomes"]:
                    name, price = out["name"], float(out["price"])
                    if name not in best or price > best[name]["price"]:
                        best[name] = {"price": price, "book": bm_name}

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

        p1 = (1 / d1["price"]) / inv_sum
        p2 = (1 / d2["price"]) / inv_sum
        max_total = min(MAX_PER_BOOK_COP / p1, MAX_PER_BOOK_COP / p2)

        stake1 = round_cop(max_total * p1)
        stake2 = round_cop(max_total * p2)
        total_invested = stake1 + stake2
        min_return = min(stake1 * d1["price"], stake2 * d2["price"])
        net_profit = int(min_return - total_invested)

        if net_profit <= 0:
            continue

        evento = f"{ev['home_team']} vs {ev['away_team']}"
        row = {
            "timestamp_utc": now_str,
            "event_id": ev_id,
            "evento": evento,
            "deporte": ev.get("sport_title", ""),
            "casa_1": d1["book"],
            "sel_1": s1,
            "cuota_1": d1["price"],
            "stake_1_cop": stake1,
            "casa_2": d2["book"],
            "sel_2": s2,
            "cuota_2": d2["price"],
            "stake_2_cop": stake2,
            "margen_pct": round(margin_pct, 2),
            "ganancia_neta_cop": net_profit,
            "estado": "SIMULADA",
        }
        append_ledger(row)
        seen_events.add(ev_id)
        acc_profit += net_profit
        found_new += 1

        msg = (
            f"🧪 <b>[SIMULACIÓN ARBITRAJE]</b>\n"
            f"🏟 <b>{evento}</b> ({ev.get('sport_title', '')})\n\n"
            f"1️⃣ <b>{d1['book']}</b> ({s1}) @ <b>{d1['price']}</b> → ${stake1:,} COP\n"
            f"2️⃣ <b>{d2['book']}</b> ({s2}) @ <b>{d2['price']}</b> → ${stake2:,} COP\n\n"
            f"📈 Margen: <b>{margin_pct:.2f}%</b>\n"
            f"💵 Ganancia neta sim: <b>+${net_profit:,} COP</b>\n"
            f"🏦 Acumulado 5 días: <b>+${acc_profit:,} COP</b>\n"
            f"🔋 Créditos API restantes: {remaining}"
        )
        send_telegram(msg)

    print(f"[INFO] Nuevos arbitrajes encontrados: {found_new}")
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and found_new == 0:
        send_telegram(
            f"✅ <b>[TEST OK]</b> Escáner corriendo sin errores.\n"
            f"Eventos revisados: {len(events)} | Nuevos arbs ≥{MIN_MARGIN_PCT}%: 0\n"
            f"🔋 Créditos API restantes: {remaining}"
        )


if __name__ == "__main__":
    main()
