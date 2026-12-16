import csv, io, os, time, threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone, timedelta
import requests

TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"]).strip()
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
CSV_URL = "https://raw.githubusercontent.com/migueltegxd-coder/arb-scanner-co/main/sim_ledger.csv"
CO_TZ = timezone(timedelta(hours=-5))
BANCA_INICIAL = 60000
ML_TARGET = 50

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, format, *args):
        pass

def start_health_server():
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), HealthHandler).serve_forever()

def send_msg(chat_id, text):
    requests.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
        timeout=15,
    )

def fetch_ledger():
    r = requests.get(f"{CSV_URL}?t={int(time.time())}", timeout=15)
    if r.status_code == 404:
        return []
    r.raise_for_status()
    return list(csv.DictReader(io.StringIO(r.text)))

def get_risky_value_bets():
    if not ODDS_API_KEY:
        return "\u26a0\ufe0f Falta agregar la variable <code>ODDS_API_KEY</code> en Render (Environment)."
    resp = requests.get(
        "https://api.the-odds-api.com/v4/sports/upcoming/odds",
        params={"apiKey": ODDS_API_KEY, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal"},
        timeout=20,
    )
    resp.raise_for_status()
    remaining = resp.headers.get("x-requests-remaining", "?")
    picks = []

    for ev in resp.json():
        bms = ev.get("bookmakers", [])
        if len(bms) < 5:
            continue
        prices_by_out = {}
        best_by_out = {}
        for bm in bms:
            for mkt in bm.get("markets", []):
                if mkt["key"] != "h2h":
                    continue
                for out in mkt["outcomes"]:
                    name, p = out["name"], float(out["price"])
                    prices_by_out.setdefault(name, []).append(p)
                    if name not in best_by_out or p > best_by_out[name][0]:
                        best_by_out[name] = (p, bm["title"])
        if len(prices_by_out) < 2:
            continue
        avg_probs = {k: 1.0 / (sum(v) / len(v)) for k, v in prices_by_out.items()}
        total_p = sum(avg_probs.values())
        for name, (best_odd, book) in best_by_out.items():
            fair_prob = avg_probs[name] / total_p
            ev_pct = ((fair_prob * best_odd) - 1.0) * 100
            if 2.10 <= best_odd <= 4.50 and ev_pct >= 2.0:
                picks.append({
                    "evento": f"{ev['home_team']} vs {ev['away_team']}",
                    "deporte": ev.get("sport_title", ""),
                    "sel": name, "cuota": best_odd, "casa": book,
                    "prob": round(fair_prob * 100, 1), "ev": round(ev_pct, 1),
                })

    picks.sort(key=lambda x: x["ev"], reverse=True)
    if not picks:
        return f"\U0001F525 Sin apuestas arriesgadas con ventaja (+EV) en este momento.\n\U0001F50B Cr\u00e9ditos API: {remaining}"

    lines = ["\U0001F525 <b>TOP 3 ARRIESGADAS CON VALOR (+EV)</b>\n<i>(Cuota 2.10–4.50 | Stake sugerido: $5,000 COP)</i>\n"]
    for i, p in enumerate(picks[:3], 1):
        ganancia = int(5000 * (p["cuota"] - 1))
        lines.append(
            f"{i}. <b>{p['evento']}</b> ({p['deporte']})\n"
            f"   \U0001F3AF Pick: <b>{p['sel']}</b> @ <b>{p['cuota']}</b> ({p['casa']})\n"
            f"   \U0001F4CA Prob real: <b>{p['prob']}%</b> | Ventaja: <b>+{p['ev']}% EV</b>\n"
            f"   \U0001F4B5 Si acierta ($5k): <b>+${ganancia:,} COP</b>"
        )
    lines.append(f"\n\U0001F50B Cr\u00e9ditos API restantes: {remaining}")
    return "\n".join(lines)

def handle_command(cmd):
    if cmd == "/riesgo":
        return get_risky_value_bets()

    rows = fetch_ledger()
    today_str = datetime.now(CO_TZ).strftime("%Y-%m-%d")

    if cmd in ("/start", "/ayuda", "/help"):
        return (
            "\U0001F916 <b>PANEL DE CONTROL - ARB SCANNER CO</b>\n\n"
            "\u2699\ufe0f /estado - Cupos de hoy (Ma\u00f1ana/Tarde)\n"
            "\U0001F3E6 /banca - Saldo virtual, ganancia y ROI %\n"
            "\U0001F4CB /hoy - Apuestas simuladas de hoy\n"
            "\U0001F9E0 /ml - Avance del dataset ML\n"
            "\U0001F525 /riesgo - Top 3 arriesgadas alto potencial (+EV)"
        )
    if not rows:
        return "\U0001F4ED A\u00fan no hay apuestas en <code>sim_ledger.csv</code>."

    if cmd == "/banca":
        profit = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in rows)
        cerradas = sum(1 for r in rows if r.get("estado") == "CERRADA")
        roi = (profit / BANCA_INICIAL) * 100
        return (
            f"\U0001F3E6 <b>ESTADO DE BANCA (SIMULACI\u00d3N)</b>\n\n"
            f"\U0001F4B5 Inicial: <b>${BANCA_INICIAL:,} COP</b>\n"
            f"\U0001F4C8 Ganancia: <b>+${profit:,} COP</b>\n"
            f"\U0001F4B0 Actual: <b>${BANCA_INICIAL + profit:,} COP</b>\n"
            f"\U0001F4CA ROI: <b>{roi:.2f}%</b> | \U0001F9FE Total: <b>{len(rows)}</b> (\U0001F3C1 {cerradas} cerradas)"
        )

    if cmd == "/estado":
        hoy = [r for r in rows if r.get("fecha_co") == today_str]
        m = sum(1 for r in hoy if r.get("bloque") == "MANANA")
        t = sum(1 for r in hoy if r.get("bloque") == "TARDE")
        last = rows[-1]
        return (
            f"\u2699\ufe0f <b>ESTADO MOTOR V2</b> ({today_str})\n\n"
            f"\U0001F305 Ma\u00f1ana: <b>{m}/2</b> | \U0001F307 Tarde: <b>{t}/2</b>\n"
            f"\U0001F552 \u00daltima: {last.get('timestamp_co', 'N/A')}\n"
            f"\U0001F3DF Evento: {last.get('evento', 'N/A')}"
        )

    if cmd == "/hoy":
        hoy = [r for r in rows if r.get("fecha_co") == today_str]
        if not hoy:
            return f"\U0001F4C5 Hoy ({today_str}) no hay apuestas registradas."
        lines = [f"\U0001F4CB <b>APUESTAS DE HOY ({today_str})</b>\n"]
        for i, r in enumerate(hoy, 1):
            ico = "\U0001F3C1" if r.get("estado") == "CERRADA" else "\u23f3"
            lines.append(
                f"{i}. {ico} [{r.get('bloque')}] <b>{r.get('evento')}</b>\n"
                f"   \U0001F4C8 {r.get('margen_pct')}% | \U0001F9E0 {r.get('ml_score')} | \U0001F4B5 +${int(float(r.get('ganancia_neta_cop', 0))):,}"
            )
        return "\n".join(lines)

    if cmd == "/ml":
        n = len(rows)
        scores = [float(r["ml_score"]) for r in rows if r.get("ml_score")]
        margins = [float(r["margen_pct"]) for r in rows if r.get("margen_pct")]
        avg_s = sum(scores) / len(scores) if scores else 0
        avg_m = sum(margins) / len(margins) if margins else 0
        st = "\U0001F7E2 Listo para RandomForest" if n >= ML_TARGET else f"\U0001F7E1 Recolectando ({n}/{ML_TARGET})"
        return (
            f"\U0001F9E0 <b>ESTADO MACHINE LEARNING</b>\n\n"
            f"\U0001F4E6 Dataset: <b>{n} apuestas</b>\n"
            f"\U0001F3AF Estado: {st}\n"
            f"\u2b50 ML Score prom: <b>{avg_s:.2f}</b> | \U0001F4C8 Margen: <b>{avg_m:.2f}%</b>"
        )

    return "\u2753 Comando no reconocido. Escribe /ayuda"

def main():
    threading.Thread(target=start_health_server, daemon=True).start()
    print("Bot interactivo 24/7 activo con /riesgo...")
    offset = 0
    while True:
        try:
            r = requests.get(
                f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates",
                params={"timeout": 30, "offset": offset},
                timeout=35,
            ).json()
            for upd in r.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message", {})
                cid = str(msg.get("chat", {}).get("id", ""))
                txt = (msg.get("text") or "").strip().split()[0].lower() if msg.get("text") else ""
                if cid == TG_CHAT_ID and txt.startswith("/"):
                    send_msg(cid, handle_command(txt))
        except Exception as e:
            print(f"[ERROR] {e}")
            time.sleep(5)

if __name__ == "__main__":
    main()
