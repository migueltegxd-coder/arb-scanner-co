import csv
import os
from datetime import datetime, timezone, timedelta
import requests

API_KEY = os.environ["ODDS_API_KEY"].strip()
TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

LEDGER_FILE = "sim_ledger.csv"
MAX_PER_BOOK_PER_BET_COP = 15000  # 2 apuestas simultáneas x $15k = $30k por casa ($60k total)
BETS_PER_BLOCK = 2                # 2 en la mañana + 2 en la tarde = 4 al día
MIN_MARGIN_PCT = 1.0              # Umbral para que el ML Score elija las 2 mejores
ROUND_STEP = 500

CO_TZ = timezone(timedelta(hours=-5))
URL = "https://api.the-odds-api.com/v4/sports/upcoming/odds"
PARAMS = {
    "apiKey": API_KEY,
    "regions": "eu",
    "markets": "h2h",
    "oddsFormat": "decimal",
}

FIELDNAMES = [
    "fecha_co", "bloque", "timestamp_co", "event_id", "evento", "deporte",
    "casa_1", "sel_1", "cuota_1", "stake_1_cop",
    "casa_2", "sel_2", "cuota_2", "stake_2_cop",
    "margen_pct", "ganancia_neta_cop",
    "horas_al_inicio", "num_casas", "ml_score", "estado",
]


def send_telegram(text: str):
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"},
        timeout=15,
    )
    print(f"[TELEGRAM] HTTP {r.status_code}")
    r.raise_for_status()


def load_ledger_state(today_str: str, current_block: str):
    if not os.path.exists(LEDGER_FILE):
        return set(), 0, 0
    seen = set()
    total_profit = 0
    block_count = 0
    with open(LEDGER_FILE, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or "ml_score" not in reader.fieldnames:
            return set(), 0, 0
        for row in reader:
            seen.add(row["event_id"])
            total_profit += int(float(row.get("ganancia_neta_cop", 0)))
            if row.get("fecha_co") == today_str and row.get("bloque") == current_block:
                block_count += 1
    return seen, total_profit, block_count


def append_ledger(row: dict):
    needs_header = True
    if os.path.exists(LEDGER_FILE):
        with open(LEDGER_FILE, mode="r", encoding="utf-8", newline="") as f:
            first_line = f.readline()
            if "ml_score" in first_line:
                needs_header = False

    mode = "w" if needs_header else "a"
    with open(LEDGER_FILE, mode=mode, encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if needs_header:
            writer.writeheader()
        writer.writerow(row)


def round_cop(val: float) -> int:
    return max(ROUND_STEP, int(round(val / ROUND_STEP) * ROUND_STEP))


def main():
    now_co = datetime.now(CO_TZ)
    today_str = now_co.strftime("%Y-%m-%d")
    now_str = now_co.strftime("%Y-%m-%d %H:%M:%S")
    current_block = "MANANA" if now_co.hour < 12 else "TARDE"

    seen_events, acc_profit, block_count = load_ledger_state(today_str, current_block)
    slots_left = BETS_PER_BLOCK - block_count
    print(f"[INFO] Fecha CO: {today_str} | Bloque: {current_block} | Cupos libres: {slots_left}/{BETS_PER_BLOCK}")

    if slots_left <= 0:
        print("[INFO] Cupo del bloque completo. Esperando siguiente bloque.")
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            send_telegram(
                f"ℹ️ <b>[CUPO COMPLETO - {current_block}]</b>\n"
                f"Ya se ejecutaron las {BETS_PER_BLOCK}/{BETS_PER_BLOCK} apuestas simuladas de este bloque.\n"
                f"🏦 Acumulado total: <b>+${acc_profit:,} COP</b>"
            )
        return

    resp = requests.get(URL, params=PARAMS, timeout=20)
    resp.raise_for_status()
    events = resp.json()
    remaining = resp.headers.get("x-requests-remaining", "?")
    print(f"[ODDS API] Eventos: {len(events)} | Créditos restantes: {remaining}")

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
        max_total = min(MAX_PER_BOOK_PER_BET_COP / p1, MAX_PER_BOOK_PER_BET_COP / p2)

        stake1 = round_cop(max_total * p1)
        stake2 = round_cop(max_total * p2)
        total_invested = stake1 + stake2
        min_return = min(stake1 * d1["price"], stake2 * d2["price"])
        net_profit = int(min_return - total_invested)
        if net_profit <= 0:
            continue

        # Features para ML
        try:
            commence = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            hours_to_start = round(max((commence - now_utc).total_seconds() / 3600, 0.0), 2)
        except Exception:
            hours_to_start = 12.0

        time_factor = 1.25 if 1.0 <= hours_to_start <= 24.0 else 0.90
        liq_factor = min(num_books / 10.0, 1.50)
        ml_score = round(margin_pct * time_factor * liq_factor, 3)

        candidates.append({
            "fecha_co": today_str,
            "bloque": current_block,
            "timestamp_co": now_str,
            "event_id": ev_id,
            "evento": f"{ev['home_team']} vs {ev['away_team']}",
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
            "horas_al_inicio": hours_to_start,
            "num_casas": num_books,
            "ml_score": ml_score,
            "estado": "SIMULADA",
        })

    # Ordenar por ML Score y seleccionar solo los mejores hasta llenar el cupo del bloque
    candidates.sort(key=lambda x: x["ml_score"], reverse=True)
    selected = candidates[:slots_left]

    for idx, row in enumerate(selected, start=block_count + 1):
        append_ledger(row)
        acc_profit += row["ganancia_neta_cop"]

        msg = (
            f"🤖 <b>[SIMULACIÓN ML | {current_block} {idx}/{BETS_PER_BLOCK}]</b>\n"
            f"🏟 <b>{row['evento']}</b> ({row['deporte']})\n\n"
            f"1️⃣ <b>{row['casa_1']}</b> ({row['sel_1']}) @ <b>{row['cuota_1']}</b> → ${row['stake_1_cop']:,} COP\n"
            f"2️⃣ <b>{row['casa_2']}</b> ({row['sel_2']}) @ <b>{row['cuota_2']}</b> → ${row['stake_2_cop']:,} COP\n\n"
            f"🧠 ML Score: <b>{row['ml_score']}</b> | Margen: <b>{row['margen_pct']}%</b>\n"
            f"⏱ Inicia en: {row['horas_al_inicio']}h | Casas: {row['num_casas']}\n"
            f"💵 Ganancia neta sim: <b>+${row['ganancia_neta_cop']:,} COP</b>\n"
            f"🏦 Acumulado total: <b>+${acc_profit:,} COP</b>\n"
            f"🔋 Créditos API: {remaining}"
        )
        send_telegram(msg)

    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and not selected:
        send_telegram(
            f"✅ <b>[TEST V2 OK | {current_block}]</b>\n"
            f"Eventos revisados: {len(events)} | Sin arbs ≥{MIN_MARGIN_PCT}% ahora.\n"
            f"Cupo bloque: {block_count}/{BETS_PER_BLOCK} | 🔋 Créditos: {remaining}"
        )


if __name__ == "__main__":
    main()
