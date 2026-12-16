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
DIV = "\u2500" * 25

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, format, *args):
        pass

def start_health_server():
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), HealthHandler).serve_forever()

def cop(val) -> str:
    return f"${int(round(float(val))):,}".replace(",", ".")

def progress(n: int, total: int, width: int = 5) -> str:
    filled = min(width, round(width * n / total)) if total else 0
    return "\u25b0" * filled + "\u25b1" * (width - filled)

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
        return f"\u26a0\ufe0f <b>ERROR DE CONFIGURACI\u00d3N</b>\n{DIV}\nFalta <code>ODDS_API_KEY</code> en Render."
    try:
        resp = requests.get(
            "https://api.the-odds-api.com/v4/sports/upcoming/odds",
            params={"apiKey": ODDS_API_KEY, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal"},
            timeout=20,
        )
        resp.raise_for_status()
    except Exception:
        return f"\u26a0\ufe0f <b>ERROR DE CONEXI\u00d3N</b>\n{DIV}\nNo se pudo consultar the-odds-api.\n<blockquote>Intenta de nuevo en unos minutos.</blockquote>"

    remaining = resp.headers.get("x-requests-remaining", "?")
    picks = []
    for ev in resp.json():
        bms = ev.get("bookmakers", [])
        if len(bms) < 5:
            continue
        prices_by_out, best_by_out = {}, {}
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
                    "deporte": ev.get("sport_title", "Deporte"),
                    "sel": name, "cuota": best_odd, "casa": book,
                    "prob": round(fair_prob * 100, 1), "ev": round(ev_pct, 1),
                })

    picks.sort(key=lambda x: x["ev"], reverse=True)
    if not picks:
        return f"\U0001F4ED <b>SIN +EV ARRIESGADAS</b>\n{DIV}\nNo hay cuotas 2.10\u20134.50 con ventaja ahora.\n<blockquote>\U0001F50B Cr\u00e9ditos API: {remaining}</blockquote>"

    lines = [f"\u26a0\ufe0f <b>TOP 3 +EV \u00b7 ARRIESGADAS</b>\n{DIV}\n<i>Cuotas 2.10\u20134.50 \u00b7 Stake ref: $5.000</i>\n"]
    for i, p in enumerate(picks[:3], 1):
        gan = int(5000 * (p["cuota"] - 1))
        lines.append(
            f"<b>{i}. {sport_icon(p['deporte'])} {p['evento']}</b>\n"
            f"<i>{p['deporte']}</i>\n"
            f"\u00b7 \U0001F3AF <b>{p['sel']}</b> @ <code>{p['cuota']}</code> ({p['casa']})\n"
            f"\u00b7 \u26a1 +{p['ev']}% EV | Prob: {p['prob']}% | +{cop(gan)}"
        )
    lines.append(f"\n<blockquote>\u26a0\ufe0f Riesgo alto \u00b7 Validar manual\n\U0001F50B Cr\u00e9ditos API: {remaining}</blockquote>")
    return "\n".join(lines)

def handle_command(cmd):
    if cmd == "/riesgo":
        return get_risky_value_bets()

    if cmd == "/reglas":
        return (
            f"\U0001F4DC <b>REGLAS DEL SISTEMA</b>\n{DIV}\n"
            f"\u00b7 Banca prueba: <b>$60.000 COP</b>\n"
            f"\u00b7 Cupo diario: <b>4 apuestas</b> (\U0001F7E0 2 + \U0001F7E3 2)\n"
            f"\u00b7 Tope por casa: <b>$15.000 COP</b> ($30k/arb)\n"
            f"\u00b7 Umbral m\u00ednimo: <b>1.0% margen</b>\n"
            f"<blockquote>Cierre autom\u00e1tico 3h tras inicio del evento.</blockquote>"
        )

    if cmd in ("/start", "/ayuda", "/help"):
        return (
            f"\U0001F916 <b>ARB SCANNER CO \u00b7 V3</b>\n{DIV}\n"
            f"Terminal cuantitativa de arbitraje y +EV.\n\n"
            f"\U0001F4CA /estado \u2014 Cupos de hoy y \u00faltimo evento\n"
            f"\U0001F4B0 /banca \u2014 Saldo virtual y ROI %\n"
            f"\U0001F4C5 /hoy \u2014 Detalle por deporte de hoy\n"
            f"\U0001F9E0 /ml \u2014 Progreso del dataset RandomForest\n"
            f"\u26a0\ufe0f /riesgo \u2014 Top 3 arriesgadas (+EV)\n"
            f"\U0001F4DC /reglas \u2014 Par\u00e1metros de capital"
        )

    try:
        rows = fetch_ledger()
    except Exception:
        return f"\u26a0\ufe0f <b>ERROR DE LECTURA</b>\n{DIV}\nNo se pudo leer <code>sim_ledger.csv</code>."

    now_co = datetime.now(CO_TZ)
    today_str = now_co.strftime("%Y-%m-%d")
    time_str = now_co.strftime("%H:%M")

    if not rows:
        return f"\U0001F4ED <b>SIN DATOS A\u00daN</b>\n{DIV}\nNo hay apuestas en <code>sim_ledger.csv</code>."

    if cmd == "/banca":
        profit = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in rows)
        cerradas = sum(1 for r in rows if r.get("estado") == "CERRADA")
        abiertas = len(rows) - cerradas
        roi = (profit / BANCA_INICIAL) * 100
        return (
            f"\U0001F4B0 <b>BANCA</b>\n{DIV}\n"
            f"<pre>{'Inicial:':<12}{cop(BANCA_INICIAL):>12}\n"
            f"{'Acumulado:':<12}{'+' + cop(profit):>12}\n"
            f"{'Actual:':<12}{cop(BANCA_INICIAL + profit):>12}\n"
            f"{'ROI:':<12}{f'+{roi:.2f}%':>12}</pre>\n\n"
            f"<b>Actividad</b>\n"
            f"\u00b7 Total: <b>{len(rows)}</b> apuestas\n"
            f"\u00b7 \U0001F504 Abiertas: <b>{abiertas}</b> | \u2705 Cerradas: <b>{cerradas}</b>\n"
            f"<blockquote>Actualizado {time_str} UTC-5</blockquote>"
        )

    if cmd == "/estado":
        hoy = [r for r in rows if r.get("fecha_co") == today_str]
        m = sum(1 for r in hoy if r.get("bloque") == "MANANA")
        t = sum(1 for r in hoy if r.get("bloque") == "TARDE")
        last = rows[-1]
        dep = last.get("deporte", "Deporte")
        st_ico = "\u2705" if last.get("estado") == "CERRADA" else "\U0001F504"
        return (
            f"\U0001F4CA <b>ESTADO DE HOY</b>\n{DIV}\n"
            f"\U0001F4C5 {today_str} \u00b7 {time_str} UTC-5\n\n"
            f"\U0001F7E0 MA\u00d1ANA  {progress(m, 2, 2)} <b>{m}/2</b>\n"
            f"\U0001F7E3 TARDE   {progress(t, 2, 2)} <b>{t}/2</b>\n\n"
            f"<b>\u00daltimo evento</b>\n"
            f"\u00b7 {sport_icon(dep)} {last.get('evento', 'N/A')} (<i>{dep}</i>)\n"
            f"\u00b7 {st_ico} {last.get('estado', 'SIMULADA')} \u00b7 {last.get('timestamp_co', '')[-8:-3]}\n"
            f"<blockquote>Escaneo autom\u00e1tico cada 2 horas</blockquote>"
        )

    if cmd == "/hoy":
        hoy = [r for r in rows if r.get("fecha_co") == today_str]
        if not hoy:
            return f"\U0001F4ED <b>SIN APUESTAS HOY</b>\n{DIV}\nA\u00fan no hay registros para {today_str}."
        tot_day = sum(int(float(r.get("ganancia_neta_cop", 0))) for r in hoy)
        lines = [f"\U0001F4C5 <b>APUESTAS DE HOY</b> ({today_str})\n{DIV}"]
        for b_key, b_lbl in (("MANANA", "\U0001F7E0 <b>MA\u00d1ANA</b>"), ("TARDE", "\U0001F7E3 <b>TARDE</b>")):
            sub = [r for r in hoy if r.get("bloque") == b_key]
            lines.append(f"\n{b_lbl}")
            if not sub:
                lines.append("\u00b7 \u25b1 Sin apuestas a\u00fan")
            for r in sub:
                ico = "\u2705" if r.get("estado") == "CERRADA" else "\U0001F504"
                dep = r.get("deporte", "")
                lines.append(
                    f"\u00b7 {ico} {sport_icon(dep)} <b>{r.get('evento')}</b>\n"
                    f"  <i>{dep}</i> \u00b7 {r.get('margen_pct')}% \u26a1 \u00b7 +{cop(r.get('ganancia_neta_cop', 0))}"
                )
        lines.append(f"\n<blockquote>Total d\u00eda: {len(hoy)} apuestas \u00b7 +{cop(tot_day)}</blockquote>")
        return "\n".join(lines)

    if cmd == "/ml":
        n = len(rows)
        scores = [float(r["ml_score"]) for r in rows if r.get("ml_score")]
        margins = [float(r["margen_pct"]) for r in rows if r.get("margen_pct")]
        avg_s = sum(scores) / len(scores) if scores else 0
        avg_m = sum(margins) / len(margins) if margins else 0
        pct = min(int((n / ML_TARGET) * 100), 100)
        rem = max(ML_TARGET - n, 0)
        eta = f"~{max(1, rem // 4)} d\u00edas (4/d\u00eda)" if rem else "Listo para entrenar"
        return (
            f"\U0001F9E0 <b>ML SCORE \u00b7 DATASET</b>\n{DIV}\n"
            f"<pre>{'Muestras:':<12}{f'{n} / {ML_TARGET}':>12}\n"
            f"{'Progreso:':<12}{f'{progress(n, ML_TARGET)} {pct}%':>12}\n"
            f"{'Score prom:':<12}{f'{avg_s:.2f}':>12}\n"
            f"{'Margen:':<12}{f'{avg_m:.2f}%':>12}</pre>\n"
            f"<blockquote>Faltan {rem} muestras para RandomForest.\nETA: {eta}</blockquote>"
        )

    return "\u2753 Comando no reconocido. Escribe /ayuda"

def main():
    threading.Thread(target=start_health_server, daemon=True).start()
    print("Bot V3 Institucional activo 24/7...")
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
