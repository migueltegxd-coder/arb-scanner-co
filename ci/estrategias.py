"""Simulador de 5 estrategias + CLV del tracker personal, a 0 creditos extra.

Corre en GitHub Actions despues del scanner V4 y usa SOLO el payload h2h que el
scanner ya descargo (odds_snapshot.json). Escribe en la rama app-data, nunca en main:
  - sim_estrategias.csv   registro de picks E1-E5 (topes diarios) + CLV
  - mis_personales.json   solo actualiza cuota/fair de cierre y CLV de tus apuestas
  - personales_snapshot.json  1 pick por estrategia + Top 10 del corte

Devig: Shin contra Pinnacle (principal); una senal solo vale si tambien es +EV con Power.
Familia Value = E2/E3/E4 deduplicada por event_id. E5 es solo simulacion.
Reglas: E2-E5 NO se liquidan como ganadas automaticamente. El CLV se congela en
la ultima lectura antes del inicio del evento (cierre aproximado, resolucion 2 h).
"""
import base64, csv, io, json, os, sys, time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import requests  # noqa: E402
from app import strategies as S  # noqa: E402

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
BRANCH = "app-data"
H = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"}
CO = timezone(timedelta(hours=-5))
CAPS = {"E1": 4, "E2": 5, "E3": 5, "E4": 4, "E5": 2}
FIELDS = ["fecha_co", "ts_utc", "estrategia", "familia", "event_id", "evento", "deporte", "commence", "sel", "casa",
          "cuota", "p_fair", "p_power", "fair_odd", "ev_pct", "ev_power", "min_cuota", "stake", "fair_cierre", "clv_pct",
          "ts_cierre", "estado", "resultado"]


def gh_get(path):
    r = requests.get(f"https://api.github.com/repos/{REPO}/contents/{path}", headers=H,
                     params={"ref": BRANCH}, timeout=20)
    if r.status_code == 404:
        return None, None
    r.raise_for_status()
    j = r.json()
    return base64.b64decode(j["content"]).decode("utf-8"), j["sha"]


def gh_put(path, text, sha, msg):
    body = {"message": msg, "branch": BRANCH, "content": base64.b64encode(text.encode()).decode()}
    if sha:
        body["sha"] = sha
    r = requests.put(f"https://api.github.com/repos/{REPO}/contents/{path}", headers=H, json=body, timeout=30)
    return r.status_code in (200, 201), r


def rmw(path, mutate, msg, default=""):
    """Lee-modifica-escribe con reintento si otro escritor (la app) cambio el archivo."""
    for i in range(5):
        text, sha = gh_get(path)
        new = mutate(text if text is not None else default)
        if new is None or new == text:
            return
        ok, r = gh_put(path, new, sha, msg)
        if ok:
            print(f"{path}: guardado")
            return
        print(f"{path}: intento {i + 1} -> {r.status_code}")
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"no se pudo guardar {path}")


def parse_ts(s):
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def main():
    snap_path = os.path.join(ROOT, "odds_snapshot.json")
    if not os.path.exists(snap_path):
        print("sin snapshot: nada que hacer")
        return
    snap = json.load(open(snap_path, encoding="utf-8"))
    events = snap["events"]
    now = parse_ts(snap["ts_utc"])
    today = now.astimezone(CO).strftime("%Y-%m-%d")
    by_id = {e["id"]: e for e in events}
    fair_cache = {e["id"]: S.fair_probs(e["books"]) for e in events if len(e["books"]) >= S.MIN_BOOKS}

    def fair_of(eid, sel):
        f = fair_cache.get(eid)
        return f.get(sel) if f else None

    picks = S.compute_all(events, now)

    # ------------------------------------------------------------ personales_snapshot.json
    snap_out = {"ts_utc": snap["ts_utc"], "eventos": len(events),
                "devig": "shin (principal) + power (stress-test)",
                "top_por_estrategia": {k: (picks[k][0] if picks[k] else None) for k in CAPS},
                "familia_value": picks["VALUE"], "top10_ev": picks["top10"], "top10_prob": picks["top10_prob"],
                "meta": picks["meta"]}
    rmw("personales_snapshot.json", lambda _t: json.dumps(snap_out, ensure_ascii=False, default=str),
        "snapshot: personales")

    # ------------------------------------------------------------ sim_estrategias.csv
    def mut_sim(text):
        rows = list(csv.DictReader(io.StringIO(text))) if text.strip() else []
        # 1) CLV de filas abiertas (0 creditos: mismo payload)
        for r in rows:
            if r.get("estado") != "ABIERTA":
                continue
            try:
                start = parse_ts(r["commence"])
            except Exception:
                continue
            if start <= now:
                r["estado"] = "CLV_CERRADO"      # sin liquidar: resultado queda vacio
                continue
            ids, sels = r["event_id"].split("+"), r["sel"].split(" | ")
            if r["estrategia"] == "E1":
                ids, sels = ids[:1], sels[:1]    # CLV de la pata 1, igual que el ledger V4
            fp = 1.0
            for eid, sel in zip(ids, sels):
                f = fair_of(eid, sel)
                if not f:
                    fp = None
                    break
                fp *= f
            if fp:
                cuota = float(str(r["cuota"]).split(" | ")[0])
                r["fair_cierre"] = round(1 / fp, 3)
                r["clv_pct"] = round((cuota * fp - 1) * 100, 2)
                r["ts_cierre"] = snap["ts_utc"]
        # 2) nuevos picks con topes diarios por estrategia
        fam = lambda k: S.STRATS[k]["familia"]
        # Familia Value (E2/E3/E4): un partido se registra una sola vez en toda la familia
        seen = {(r.get("familia") or fam(r["estrategia"]), r["event_id"]) for r in rows}
        for k, cap in CAPS.items():
            used = sum(1 for r in rows if r["estrategia"] == k and r["fecha_co"] == today)
            for p in picks[k]:
                if used >= cap:
                    break
                if k == "E1":
                    row = {"event_id": p["event_id"], "evento": p["evento"], "deporte": p["deporte"],
                           "commence": p["commence"], "sel": f"{p['sel_1']} | {p['sel_2']}",
                           "casa": f"{p['casa_1']} | {p['casa_2']}", "cuota": f"{p['cuota_1']} | {p['cuota_2']}",
                           "ev_pct": p["margen"], "stake": p["stake_1"] + p["stake_2"]}
                elif k == "E5":
                    a, b = p["patas"]
                    row = {"event_id": f"{a['event_id']}+{b['event_id']}", "evento": f"{a['evento']} + {b['evento']}",
                           "deporte": f"{a['deporte']} + {b['deporte']}", "commence": p["commence"],
                           "sel": f"{a['sel']} | {b['sel']}", "casa": f"{a['casa']} | {b['casa']}",
                           "cuota": p["cuota"], "p_fair": round(a["p_fair"] * b["p_fair"], 4),
                           "fair_odd": round(1 / (a["p_fair"] * b["p_fair"]), 3), "ev_pct": p["ev"], "ev_power": p["ev_power"],
                           "min_cuota": p["min_cuota"], "stake": 1000}
                else:
                    row = {"event_id": p["event_id"], "evento": p["evento"], "deporte": p["deporte"],
                           "commence": p["commence"], "sel": p["sel"], "casa": p["casa"], "cuota": p["cuota"],
                           "p_fair": round(p["p_fair"], 4), "p_power": round(p["p_power"], 4),
                           "fair_odd": p["fair_odd"], "ev_pct": p["ev"], "ev_power": p["ev_power"],
                           "min_cuota": p["min_cuota"], "stake": p["stake"]}
                if (fam(k), row["event_id"]) in seen:
                    continue
                row.update({"fecha_co": today, "ts_utc": snap["ts_utc"], "estrategia": k, "familia": fam(k),
                            "fair_cierre": "", "clv_pct": "", "ts_cierre": "", "estado": "ABIERTA", "resultado": ""})
                rows.append(row)
                seen.add((fam(k), row["event_id"]))
                used += 1
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
        return out.getvalue()

    rmw("sim_estrategias.csv", mut_sim, "sim: estrategias E1-E5 + CLV")

    # ------------------------------------------------------------ mis_personales.json (solo CLV)
    def mut_pers(text):
        try:
            data = json.loads(text) if text.strip() else None
        except ValueError:
            return None
        if not data:
            return None
        changed = False
        for a in data.get("apuestas", []):
            if not a.get("event_id") or not a.get("commence"):
                continue
            try:
                if parse_ts(a["commence"]) <= now:
                    continue
            except Exception:
                continue
            fp = 1.0
            for eid, sel in zip(str(a["event_id"]).split("+"), str(a.get("sel", "")).split(" + ")):
                f = fair_of(eid, sel)
                if not f:
                    fp = None
                    break
                fp *= f
            if fp and a.get("cuota_tomada"):
                a["fair_cierre"] = round(1 / fp, 3)
                a["p_cierre"] = round(fp, 4)       # prob Shin de cierre: Brier del mercado
                a["clv_pct"] = round((float(a["cuota_tomada"]) * fp - 1) * 100, 2)
                a["clv_cierre"] = a["clv_pct"]
                a["ts_cierre"] = snap["ts_utc"]
                changed = True
        return json.dumps(data, ensure_ascii=False, indent=1) if changed else None

    rmw("mis_personales.json", mut_pers, "personales: CLV a 0 creditos")


if __name__ == "__main__":
    main()
