import csv, io, os, time, threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone, timedelta
import requests

TG_TOKEN = os.environ["TELEGRAM_TOKEN"].strip()
TG_CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"]).strip()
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
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()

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

def handle_command(cmd):
    rows = fetch_ledger()
    today_str = datetime.now(CO_TZ).strftime("%Y-%m-%d")

    if cmd in ("/start", "/ayuda", "/help"):
        return (
            "\U0001F916 <b>PANEL DE CONTROL - ARB SCANNER CO</b>\n\n"
            "\u2699\ufe0f /estado - Cupos de hoy (Ma\u00f1ana/Tarde)\n"
            "\U0001F3E6 /banca - Saldo virtual, ganancia y ROI %\n"
            "\U0001F4CB /hoy - Apuestas simuladas de hoy\n"
            "\U0001F9E0 /ml - Avance del dataset ML"
        )
    if not rows:
        return "\U0001F4ED A\u00fan no hay apuestas en <code>sim_ledger.csv</code>."

    if cmd == "/banca":
        profit = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in rows)
        roi = (profit / BANCA_INICIAL) * 100
        return (
            f"\U0001F3E6 <b>ESTADO DE BANCA (SIMULACI\u00d3N)</b>\n\n"
            f"\U0001F4B5 Inicial: <b>${BANCA_INICIAL:,} COP</b>\n"
            f"\U0001F4C8 Ganancia: <b>+${profit:,} COP</b>\n"
            f"\U0001F4B0 Actual: <b>${BANCA_INICIAL + profit:,} COP</b>\n"
            f"\U0001F4CA ROI: <b>{roi:.2f}%</b> | \U0001F9FE Apuestas: <b>{len(rows)}</b>"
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
            lines.append(
                f"{i}. [{r.get('bloque')}] <b>{r.get('evento')}</b>\n"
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
    print("Bot interactivo 24/7 activo en la nube...")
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
