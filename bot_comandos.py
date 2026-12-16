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
CLV_TARGET = 50
DIV = "\u2500" * 25

class HealthHandler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, format, *args):
        pass

def start_health_server():
    # App movil V4 (PWA + API en vivo). Si falla, vuelve al servidor de salud simple.
    try:
        from app.app_server import serve
        serve()
    except Exception as e:
        print(f"[APP ERROR] {e}")
        HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), HealthHandler).serve_forever()

def cop(val) -> str:
    return f"${int(round(float(val))):,}".replace(",", ".")

def progress(n: int, total: int, width: int = 5) -> str:
    filled = min(width, round(width * n / total)) if total else 0
    return "\u25b0" * filled + "\u25b1" * (width - filled)

def devig_power(cuotas):
    q = [1.0 / c for c in cuotas]
    lo, hi = 0.5, 1.5
    for _ in range(40):
        k = (lo + hi) / 2
        if sum(qi ** k for qi in q) < 1.0:
            hi = k
        else:
            lo = k
    k = (lo + hi) / 2
    return [qi ** k for qi in q]

def devig_shin(cuotas):
    """Metodo de Shin (Python puro), referencia principal del Devig Dual."""
    q = [1.0 / c for c in cuotas]
    B = sum(q)
    if B <= 1.0:
        return [qi / B for qi in q]

    def probs(z):
        return [((z * z + 4 * (1 - z) * qi * qi / B) ** 0.5 - z) / (2 * (1 - z)) for qi in q]
    lo, hi = 0.0, 0.4
    for _ in range(60):
        z = (lo + hi) / 2
        if sum(probs(z)) > 1.0:
            lo = z
        else:
            hi = z
    p = probs((lo + hi) / 2)
    t = sum(p)
    return [x / t for x in p]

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

def scan_ev_picks(min_odd, max_odd, min_ev=2.0):
    if not ODDS_API_KEY:
        return None, None, f"\u26a0\ufe0f <b>ERROR DE CONFIGURACI\u00d3N</b>\n{DIV}\nFalta <code>ODDS_API_KEY</code> en Render."
    try:
        resp = requests.get(
            "https://api.the-odds-api.com/v4/sports/upcoming/odds",
            params={"apiKey": ODDS_API_KEY, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal"},
            timeout=20,
        )
        resp.raise_for_status()
    except Exception:
        return None, None, f"\u26a0\ufe0f <b>ERROR DE CONEXI\u00d3N</b>\n{DIV}\nNo se pudo consultar the-odds-api."

    remaining = resp.headers.get("x-requests-remaining", "?")
    picks = []
    for ev in resp.json():
        bms = ev.get("bookmakers", [])
        if len(bms) < 6:
            continue
        try:  # nunca cuotas en vivo: 'upcoming' incluye eventos ya empezados
            if datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                continue
        except Exception:
            continue
        prices_by_out, best_by_out, pin_by_out = {}, {}, {}
        for bm in bms:
            is_pin = "pinnacle" in bm["title"].lower()
            for mkt in bm.get("markets", []):
                if mkt["key"] != "h2h":
                    continue
                for out in mkt["outcomes"]:
                    name, p = out["name"], float(out["price"])
                    prices_by_out.setdefault(name, []).append(p)
                    if is_pin:
                        pin_by_out[name] = p
                    if name not in best_by_out or p > best_by_out[name][0]:
                        best_by_out[name] = (p, bm["title"])
        if len(prices_by_out) < 2:
            continue

        names = list(prices_by_out.keys())
        use_pin = len(pin_by_out) == len(names)
        ref_odds = [pin_by_out[n] for n in names] if use_pin else [sum(prices_by_out[n]) / len(prices_by_out[n]) for n in names]
        fair_probs = dict(zip(names, devig_shin(ref_odds)))      # Shin: referencia principal
        power_probs = dict(zip(names, devig_power(ref_odds)))    # Power: stress-test

        best_ev_for_ev = None
        for name, (best_odd, book) in best_by_out.items():
            p_fair = fair_probs[name]
            ev_pct = ((p_fair * best_odd) - 1.0) * 100
            ev_power = ((power_probs[name] * best_odd) - 1.0) * 100
            if min_odd <= best_odd <= max_odd and ev_pct >= min_ev and ev_power > 0:
                item = {
                    "event_id": ev["id"],
                    "evento": f"{ev['home_team']} vs {ev['away_team']}",
                    "deporte": ev.get("sport_title", "Deporte"),
                    "sel": name, "cuota": best_odd, "casa": book,
                    "p_fair": p_fair, "prob": round(p_fair * 100, 1), "ev": round(ev_pct, 1),
                    "ref": "Pinnacle" if use_pin else "Consenso",
                }
                if not best_ev_for_ev or item["ev"] > best_ev_for_ev["ev"]:
                    best_ev_for_ev = item
        if best_ev_for_ev:
            picks.append(best_ev_for_ev)

    picks.sort(key=lambda x: x["ev"], reverse=True)
    return picks, remaining, None

def get_risky_value_bets():
    picks, remaining, err = scan_ev_picks(2.10, 4.50, 2.0)
    if err:
        return err
    if not picks:
        return f"\U0001F4ED <b>SIN +EV REALES</b>\n{DIV}\nSin cuotas 2.10\u20134.50 con +EV tras Devig Dual (Shin + Power).\n<blockquote>\U0001F50B Cr\u00e9ditos API: {remaining}</blockquote>"

    lines = [f"\u26a0\ufe0f <b>TOP 3 +EV \u00b7 DEVIG DUAL</b>\n{DIV}\n<i>Kelly 0.25x (tope 3% banca)</i>\n"]
    for i, p in enumerate(picks[:3], 1):
        kelly_full = ((p["cuota"] * p["p_fair"]) - 1.0) / (p["cuota"] - 1.0)
        stake = max(1000, int(round((BANCA_INICIAL * min(max(kelly_full * 0.25, 0.0), 0.03)) / 500) * 500))
        gan = int(stake * (p["cuota"] - 1))
        lines.append(
            f"<b>{i}. {sport_icon(p['deporte'])} {p['evento']}</b>\n"
            f"<i>{p['deporte']} \u00b7 Ref: {p['ref']}</i>\n"
            f"\u00b7 \U0001F3AF <b>{p['sel']}</b> @ <code>{p['cuota']}</code> ({p['casa']})\n"
            f"\u00b7 \u26a1 +{p['ev']}% EV | Prob: {p['prob']}%\n"
            f"\u00b7 \U0001F4B5 Stake Kelly: <code>{cop(stake)}</code> \u2192 +{cop(gan)}"
        )
    lines.append(f"\n<blockquote>\u26a0\ufe0f Riesgo controlado \u00b7 Validar manual\n\U0001F50B Cr\u00e9ditos API: {remaining}</blockquote>")
    return "\n".join(lines)

def get_parlay_ev():
    picks, remaining, err = scan_ev_picks(1.60, 2.50, 2.0)
    if err:
        return err
    if len(picks) < 2:
        return (
            f"\U0001F4ED <b>SIN COMBINADA +EV</b>\n{DIV}\n"
            f"Se requieren 2 patas independientes (1.60\u20132.50) con EV \u2265 2%.\n"
            f"<blockquote>No forzamos parlays con vig multiplicado.\n\U0001F50B Cr\u00e9ditos API: {remaining}</blockquote>"
        )
    p1, p2 = picks[0], picks[1]
    cuota_c = round(p1["cuota"] * p2["cuota"], 2)
    prob_c = round((p1["p_fair"] * p2["p_fair"]) * 100, 1)
    ev_c = round(((p1["p_fair"] * p1["cuota"]) * (p2["p_fair"] * p2["cuota"]) - 1.0) * 100, 1)
    stake = 1000
    gan = int(stake * (cuota_c - 1))
    return (
        f"\U0001F525 <b>COMBINADA +EV (2 PATAS)</b>\n{DIV}\n"
        f"<i>Regla anti-ruina \u00b7 Eventos independientes</i>\n\n"
        f"1\ufe0f\u20e3 {sport_icon(p1['deporte'])} <b>{p1['evento']}</b>\n"
        f"   <i>{p1['deporte']}</i> \u00b7 \U0001F3AF <b>{p1['sel']}</b> @ <code>{p1['cuota']}</code> ({p1['casa']})\n"
        f"   \u26a1 +{p1['ev']}% EV | Prob: {p1['prob']}%\n\n"
        f"2\ufe0f\u20e3 {sport_icon(p2['deporte'])} <b>{p2['evento']}</b>\n"
        f"   <i>{p2['deporte']}</i> \u00b7 \U0001F3AF <b>{p2['sel']}</b> @ <code>{p2['cuota']}</code> ({p2['casa']})\n"
        f"   \u26a1 +{p2['ev']}% EV | Prob: {p2['prob']}%\n\n"
        f"<pre>{'Cuota Combo:':<13}{cuota_c:>11}\n"
        f"{'Prob Real:':<13}{f'{prob_c}%':>11}\n"
        f"{'EV Compuesto:':<13}{f'+{ev_c}%':>11}\n"
        f"{'Stake Fijo:':<13}{cop(stake):>11}\n"
        f"{'Ganancia Net:':<13}{'+' + cop(gan):>11}</pre>\n"
        f"<blockquote>\u26a0\ufe0f M\u00e1x 1 combinada/d\u00eda (1.6% banca)\n\U0001F50B Cr\u00e9ditos API: {remaining}</blockquote>"
    )

def handle_command(cmd):
    if cmd == "/riesgo":
        return get_risky_value_bets()
    if cmd == "/combinada":
        return get_parlay_ev()

    if cmd == "/reglas":
        return (
            f"\U0001F4DC <b>REGLAS V4 (ANTI-OVERFITTING)</b>\n{DIV}\n"
            f"\u00b7 Banca prueba: <b>$60.000 COP</b>\n"
            f"\u00b7 Cupo diario: <b>4 apuestas</b> (\U0001F7E0 2 + \U0001F7E3 2)\n"
            f"\u00b7 Zona segura arb: <b>1.5% \u2013 5.0%</b> (1.5h\u201312h)\n"
            f"\u00b7 +EV Simple: <b>Devig Dual</b> (Shin + filtro Power) + <b>Kelly 0.25x</b>\n"
            f"\u00b7 Combinada: <b>2 patas +EV</b> (1.60\u20132.50, $1.000)\n"
            f"<blockquote>Validaci\u00f3n por CLV antes de dinero real.</blockquote>"
        )

    if cmd in ("/start", "/ayuda", "/help"):
        return (
            f"\U0001F916 <b>ARB SCANNER CO \u00b7 V4</b>\n{DIV}\n"
            f"Terminal cuantitativa (CLV + Devig Dual Shin/Power).\n\n"
            f"\U0001F4CA /estado \u2014 Cupos de hoy y \u00faltimo evento\n"
            f"\U0001F4B0 /banca \u2014 Saldo, ROI y stress-test slippage\n"
            f"\U0001F4C5 /hoy \u2014 Detalle por deporte de hoy\n"
            f"\U0001F9E0 /ml \u2014 M\u00e9tricas CLV y avance de muestra\n"
            f"\u26a0\ufe0f /riesgo \u2014 Top 3 +EV (Devig Dual + Kelly)\n"
            f"\U0001F525 /combinada \u2014 Parlay 2 patas +EV ($1.000)\n"
            f"\U0001F4DC /reglas \u2014 Par\u00e1metros V4"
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
        stressed_profit = int(profit * 0.85)
        cerradas = sum(1 for r in rows if r.get("estado") == "CERRADA")
        abiertas = len(rows) - cerradas
        roi = (profit / BANCA_INICIAL) * 100
        roi_st = (stressed_profit / BANCA_INICIAL) * 100
        return (
            f"\U0001F4B0 <b>BANCA (V4 STRESS-TEST)</b>\n{DIV}\n"
            f"<pre>{'Inicial:':<12}{cop(BANCA_INICIAL):>12}\n"
            f"{'Simulado:':<12}{cop(BANCA_INICIAL + profit):>12}\n"
            f"{'ROI Sim:':<12}{f'+{roi:.2f}%':>12}\n"
            f"{'Estresado:':<12}{cop(BANCA_INICIAL + stressed_profit):>12}\n"
            f"{'ROI Real*:':<12}{f'+{roi_st:.2f}%':>12}</pre>\n\n"
            f"<b>Actividad</b>\n"
            f"\u00b7 Total: <b>{len(rows)}</b> | \U0001F504 {abiertas} | \u2705 {cerradas}\n"
            f"<blockquote>*Estresado descuenta 15% por slippage.\nActualizado {time_str} UTC-5</blockquote>"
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
            f"<blockquote>Motor V4 activo cada 2 horas</blockquote>"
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
        margins = [float(r["margen_pct"]) for r in rows if r.get("margen_pct")]
        clvs = [float(r["clv_pct"]) for r in rows if r.get("clv_pct") not in (None, "")]
        avg_m = sum(margins) / len(margins) if margins else 0
        avg_clv = sum(clvs) / len(clvs) if clvs else 0.0
        pct = min(int((n / CLV_TARGET) * 100), 100)
        rem = max(CLV_TARGET - n, 0)
        veredicto = "\U0001F7E2 Ventaja CLV positiva" if avg_clv > 0 else "\U0001F7E1 Recolectando se\u00f1al CLV"
        return (
            f"\U0001F9E0 <b>ESTAD\u00cdSTICA &amp; CLV (V4)</b>\n{DIV}\n"
            f"<pre>{'Muestras:':<12}{f'{n} / {CLV_TARGET}':>12}\n"
            f"{'Progreso:':<12}{f'{progress(n, CLV_TARGET)} {pct}%':>12}\n"
            f"{'CLV Prom:':<12}{f'{avg_clv:+.2f}%':>12}\n"
            f"{'Margen:':<12}{f'{avg_m:.2f}%':>12}</pre>\n"
            f"<blockquote>{veredicto}\nML apagado hasta 200+ muestras (anti-overfit).\nFaltan {rem} para corte CLV.</blockquote>"
        )

    return "\u2753 Comando no reconocido. Escribe /ayuda"

def main():
    threading.Thread(target=start_health_server, daemon=True).start()
    print("Bot V4 Cuantitativo activo con /combinada...")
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

