"""Servidor de la app movil V4 (PWA) + API en vivo.

Solo libreria estandar + requests. Corre en el mismo proceso que el bot de Telegram.
- Abrir la app NO gasta creditos de the-odds-api.
- La app nunca escribe en main: sus datos van a ops.json en la rama app-data.
"""
import base64, csv, hashlib, hmac, io, json, os, re, secrets, threading, time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import requests

from app import strategies as S

REPO = os.environ.get("GH_REPO", "migueltegxd-coder/arb-scanner-co")
GH_TOKEN = os.environ.get("GH_TOKEN", "").strip()
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()
APP_PIN = os.environ.get("APP_PIN", "").strip()
APP_SECRET = (os.environ.get("APP_SECRET", "").strip() or secrets.token_hex(32)).encode()
WORKFLOW = "arb_scanner.yml"
DATA_BRANCH = "app-data"
CO_TZ = timezone(timedelta(hours=-5))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

BANCA = 60000
STRESS = 0.85
META_STRESS = 7650            # +12,75 % ROI estresado (consenso del comite)
META_ARBS = (12, 16)
MIN_CREDITS = 30
SCAN_COOLDOWN = 60
DISPATCH_COOLDOWN = 600
POLL_SECONDS = 30 if GH_TOKEN else 120
SESSION_DAYS = 30

API = f"https://api.github.com/repos/{REPO}"
RAW = f"https://raw.githubusercontent.com/{REPO}"


def clean(e):
    """Nunca mostrar llaves en mensajes de error (requests incluye la URL con apiKey)."""
    t = re.sub(r"(apiKey|api_key|token)=[^&\s'\"]+", r"\1=***", str(e))
    if ODDS_API_KEY:
        t = t.replace(ODDS_API_KEY, "***")
    if GH_TOKEN:
        t = t.replace(GH_TOKEN, "***")
    return t[:300]


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- GitHub
class GitHub:
    def __init__(self):
        self.etags, self.cache = {}, {}
        self.s = requests.Session()
        self.s.headers["Accept"] = "application/vnd.github+json"
        self.s.headers["User-Agent"] = "arb-v4-app"
        if GH_TOKEN:
            self.s.headers["Authorization"] = f"Bearer {GH_TOKEN}"

    def get_cached(self, url, params=None, raw=False):
        """GET con ETag: un 304 devuelve la copia en cache y no gasta cuota."""
        key = url + json.dumps(params or {}, sort_keys=True) + str(raw)
        h = {}
        if raw:
            h["Accept"] = "application/vnd.github.raw"
        if key in self.etags:
            h["If-None-Match"] = self.etags[key]
        r = self.s.get(url, params=params, headers=h, timeout=20)
        if r.status_code == 304:
            return self.cache[key], False
        if r.status_code == 404:
            return None, False
        r.raise_for_status()
        body = r.text if raw else r.json()
        if r.headers.get("ETag"):
            self.etags[key] = r.headers["ETag"]
        changed = self.cache.get(key) != body
        self.cache[key] = body
        return body, changed

    def file(self, path, ref):
        if GH_TOKEN:
            return self.get_cached(f"{API}/contents/{path}", {"ref": ref}, raw=True)
        r = self.s.get(f"{RAW}/{ref}/{path}", params={"t": int(time.time())}, timeout=20)
        if r.status_code == 404:
            return None, False
        r.raise_for_status()
        key = f"raw:{ref}:{path}"
        changed = self.cache.get(key) != r.text
        self.cache[key] = r.text
        return r.text, changed

    def runs(self):
        data, _ = self.get_cached(f"{API}/actions/workflows/{WORKFLOW}/runs", {"per_page": 15})
        return (data or {}).get("workflow_runs", [])

    def dispatch(self):
        if not GH_TOKEN:
            raise RuntimeError("Falta GH_TOKEN en Render")
        r = self.s.post(f"{API}/actions/workflows/{WORKFLOW}/dispatches", json={"ref": "main"}, timeout=20)
        if r.status_code != 204:
            raise RuntimeError(f"GitHub respondio {r.status_code}: {r.text[:160]}")

    def update_json(self, path, mutate, message):
        """Lee-modifica-escribe en app-data con control de SHA y reintento ante conflicto."""
        if not GH_TOKEN:
            raise RuntimeError("Falta GH_TOKEN en Render")
        url = f"{API}/contents/{path}"
        for intento in range(5):
            r = self.s.get(url, params={"ref": DATA_BRANCH}, timeout=20)
            sha, data = None, {}
            if r.status_code == 200:
                j = r.json()
                sha = j["sha"]
                try:
                    data = json.loads(base64.b64decode(j["content"]).decode("utf-8"))
                except Exception:
                    data = {}
            elif r.status_code != 404:
                r.raise_for_status()
            data = mutate(data)
            body = {"message": message, "branch": DATA_BRANCH,
                    "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=1).encode()).decode()}
            if sha:
                body["sha"] = sha
            p = self.s.put(url, json=body, timeout=30)
            if p.status_code in (200, 201):
                return data
            if p.status_code not in (409, 422):
                raise RuntimeError(f"GitHub respondio {p.status_code}: {p.text[:160]}")
            time.sleep(0.6 * (intento + 1))
        raise RuntimeError("Conflicto persistente al guardar, intenta de nuevo")


# --------------------------------------------------------------------------- Odds API
def compact(events_raw):
    out = []
    for ev in events_raw:
        books, lu = {}, ""
        for bm in ev.get("bookmakers", []):
            for m in bm.get("markets", []):
                if m.get("key") == "h2h":
                    books[bm["title"]] = {o["name"]: float(o["price"]) for o in m.get("outcomes", [])}
                    lu = max(lu, m.get("last_update") or bm.get("last_update") or "")
        out.append({"id": ev["id"], "sport": ev.get("sport_title", ""), "sport_key": ev.get("sport_key", ""),
                    "home": ev.get("home_team", ""), "away": ev.get("away_team", ""),
                    "commence": ev.get("commence_time", ""), "last_update": lu or None, "books": books})
    return out


def odds_scan():
    """1 credito: mismo endpoint y parametros que el scanner y el bot."""
    r = requests.get("https://api.the-odds-api.com/v4/sports/upcoming/odds",
                     params={"apiKey": ODDS_API_KEY, "regions": "eu", "markets": "h2h", "oddsFormat": "decimal"},
                     timeout=25)
    r.raise_for_status()
    return compact(r.json()), r.headers.get("x-requests-remaining")


def credits_free():
    """/v4/sports no consume cuota y trae los headers de uso."""
    r = requests.get("https://api.the-odds-api.com/v4/sports", params={"apiKey": ODDS_API_KEY}, timeout=15)
    r.raise_for_status()
    return r.headers.get("x-requests-remaining"), r.headers.get("x-requests-used")


# --------------------------------------------------------------------------- Estado
class Store:
    def __init__(self):
        self.gh = GitHub()
        self.cond = threading.Condition()
        self.version = 0
        self.state = {}
        self.rows = []
        self.ops = {"arbs": {}, "personal": []}
        self.pers = {"apuestas": []}      # mis_personales.json
        self.sim = []                     # sim_estrategias.csv
        self.snapshot = None          # del cron (rama app-data)
        self.fresh = None             # de un escaneo manual desde la app
        self.runs = []
        self.credits = {"remaining": None, "used": None, "ts": None, "fuente": None}
        self.alerts = []
        self.sync_ok, self.sync_err = None, None
        self.last_credit_check = 0
        self.last_scan = 0
        self.last_dispatch = 0
        self.lock = threading.Lock()
        self._seen_events = None
        self._seen_run = {}

    # ---- alertas visibles en la app
    def alert(self, nivel, titulo, texto):
        self.alerts.insert(0, {"id": secrets.token_hex(4), "ts": iso(now_utc()), "nivel": nivel,
                               "titulo": titulo, "texto": texto})
        del self.alerts[25:]

    def set_credits(self, remaining, used, fuente):
        if remaining is None:
            return
        try:
            remaining = int(float(remaining))
        except ValueError:
            return
        self.credits = {"remaining": remaining, "used": used, "ts": iso(now_utc()), "fuente": fuente}

    # ---- sincronizacion
    def poll(self):
        errs = []
        try:
            txt, _ = self.gh.file("sim_ledger.csv", "main")
            rows = list(csv.DictReader(io.StringIO((txt or "").lstrip("﻿"))))
            ids = {r.get("event_id") for r in rows}
            if self._seen_events is not None:
                for r in rows:
                    if r.get("event_id") not in self._seen_events:
                        self.alert("ok", "Nuevo arbitraje", f"{r.get('evento')} · {r.get('margen_pct')}% · +${int(float(r.get('ganancia_neta_cop') or 0)):,}".replace(",", "."))
            self._seen_events = ids
            self.rows = rows
        except Exception as e:
            errs.append(f"ledger: {clean(e)}")
        try:
            txt, _ = self.gh.file("ops.json", DATA_BRANCH)
            if txt:
                o = json.loads(txt)
                o.setdefault("arbs", {}); o.setdefault("personal", [])
                self.ops = o
        except Exception as e:
            errs.append(f"ops: {clean(e)}")
        try:
            txt, _ = self.gh.file("mis_personales.json", DATA_BRANCH)
            if txt:
                d = json.loads(txt)
                d.setdefault("apuestas", [])
                self.pers = d
            elif self.ops.get("personal"):
                self.pers = {"apuestas": list(self.ops["personal"])}   # migracion desde ops.json
        except Exception as e:
            errs.append(f"personales: {clean(e)}")
        try:
            txt, _ = self.gh.file("sim_estrategias.csv", DATA_BRANCH)
            self.sim = list(csv.DictReader(io.StringIO(txt))) if txt else []
        except Exception as e:
            errs.append(f"simulador: {clean(e)}")
        try:
            txt, ch = self.gh.file("odds_snapshot.json", DATA_BRANCH)
            if txt and (ch or self.snapshot is None):
                self.snapshot = json.loads(txt)
                if self.snapshot.get("remaining") and (not self.credits["ts"] or self.snapshot["ts_utc"] > self.credits["ts"]):
                    self.set_credits(self.snapshot["remaining"], self.snapshot.get("used"), "cron")
        except Exception as e:
            errs.append(f"snapshot: {clean(e)}")
        try:
            runs = self.gh.runs()
            for r in runs[:3]:
                prev = self._seen_run.get(r["id"])
                cur = (r["status"], r.get("conclusion"))
                if prev and prev != cur and r["status"] == "completed":
                    if r.get("conclusion") == "success":
                        self.alert("ok", "Escaneo terminado", f"Corrida {r['event']} completada")
                    else:
                        self.alert("err", "Escaneo falló", f"Corrida {r['event']}: {r.get('conclusion')}")
                elif prev is None and self._seen_run and r["status"] != "completed":
                    self.alert("info", "Escaneo en curso", f"Corrida {r['event']} iniciada")
                self._seen_run[r["id"]] = cur
            self.runs = runs
        except Exception as e:
            errs.append(f"actions: {clean(e)}")
        if ODDS_API_KEY and time.time() - self.last_credit_check > 600:
            try:
                rem, used = credits_free()
                self.set_credits(rem, used, "consulta gratis")
                self.last_credit_check = time.time()
            except Exception as e:
                errs.append(f"creditos: {clean(e)}")
        self.sync_err = "; ".join(errs) or None
        if not errs or self.rows:
            self.sync_ok = iso(now_utc())
        self.publish()

    def loop(self):
        while True:
            try:
                self.poll()
            except Exception as e:
                self.sync_err = clean(e)
            time.sleep(POLL_SECONDS)

    # ---- calculo del estado completo
    def build(self):
        now = now_utc()
        now_co = now.astimezone(CO_TZ)
        today = now_co.strftime("%Y-%m-%d")
        rows = self.rows
        marks = self.ops.get("arbs", {})

        def f(x, d=0.0):
            try:
                return float(x)
            except (TypeError, ValueError):
                return d

        hist, v4 = [], []
        for i, r in enumerate(rows, 1):
            m = f(r.get("margen_pct"))
            es_v4 = 1.5 <= m <= 5.0
            ts = r.get("timestamp_co", "")
            try:
                start = (datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CO_TZ)
                         + timedelta(hours=f(r.get("horas_al_inicio"))))
                start_iso = iso(start)
            except Exception:
                start_iso = None
            item = {
                "n": i, "fecha": r.get("fecha_co"), "bloque": r.get("bloque"), "ts": ts, "event_id": r.get("event_id"),
                "evento": r.get("evento"), "deporte": r.get("deporte"),
                "casa_1": r.get("casa_1"), "sel_1": r.get("sel_1"), "cuota_1": f(r.get("cuota_1")), "stake_1": int(f(r.get("stake_1_cop"))),
                "casa_2": r.get("casa_2"), "sel_2": r.get("sel_2"), "cuota_2": f(r.get("cuota_2")), "stake_2": int(f(r.get("stake_2_cop"))),
                "margen": m, "ganancia": int(f(r.get("ganancia_neta_cop"))), "horas": f(r.get("horas_al_inicio")),
                "inicio": start_iso, "estado": r.get("estado"), "clv": None if r.get("clv_pct") in (None, "") else f(r.get("clv_pct")),
                "v4": es_v4, "marca": marks.get(r.get("event_id")),
            }
            hist.append(item)
            if es_v4:
                v4.append(item)

        profit = sum(x["ganancia"] for x in v4)
        stressed = int(profit * STRESS)
        cerradas = [x for x in v4 if x["estado"] == "CERRADA"]
        # curva y drawdown sobre PnL estresado acumulado
        curve, acc, peak, dd = [], 0, 0, 0
        for x in v4:
            mk = x["marca"] or {}
            g = x["ganancia"] * STRESS
            if mk.get("estado") == "pata_sin_cubrir":
                g = -(min(x["stake_1"], x["stake_2"]))   # peor caso: pierde la pata cubierta
            acc += g
            peak = max(peak, acc)
            dd = max(dd, peak - acc)
            curve.append(round(acc))
        clvs = [x["clv"] for x in v4 if x["clv"] is not None and x["estado"] == "CERRADA"]
        clv_avg = round(sum(clvs) / len(clvs), 2) if clvs else None
        marcadas = [x for x in v4 if x["marca"]]
        ejec = [x for x in marcadas if x["marca"].get("estado") == "ejecutada"]
        sin_cubrir = [x for x in marcadas if x["marca"].get("estado") == "pata_sin_cubrir"]
        ejec_pct = round(100 * len(ejec) / len(marcadas), 1) if marcadas else None

        def luz(ok, sin_datos=False):
            return "gris" if sin_datos else ("verde" if ok else "rojo")
        semaforo = [
            {"k": "arbs", "label": "≥ 8 arbitrajes V4", "valor": f"{len(v4)}/8", "luz": luz(len(v4) >= 8)},
            {"k": "patas", "label": "0 patas sin cubrir", "valor": f"{len(sin_cubrir)}" if marcadas else "sin datos",
             "luz": luz(len(sin_cubrir) == 0, not marcadas)},
            {"k": "clv", "label": "CLV promedio > 0", "valor": f"{clv_avg:+.2f}% (n={len(clvs)})" if clvs else "sin datos",
             "luz": luz((clv_avg or 0) > 0, not clvs)},
            {"k": "ejec", "label": "Ejecución ≥ 70%", "valor": f"{ejec_pct}% ({len(ejec)}/{len(marcadas)})" if marcadas else "sin datos",
             "luz": luz((ejec_pct or 0) >= 70, not marcadas)},
        ]
        hoy = [x for x in hist if x["fecha"] == today]
        cupos = {"MANANA": sum(1 for x in hoy if x["bloque"] == "MANANA"),
                 "TARDE": sum(1 for x in hoy if x["bloque"] == "TARDE")}
        abiertas = [x for x in hist if x["estado"] == "SIMULADA" and x["fecha"] != today]

        # cron / actions
        runs = [{"id": r["id"], "evento": r["event"], "status": r["status"], "conclusion": r.get("conclusion"),
                 "inicio": r.get("run_started_at") or r.get("created_at"), "fin": r.get("updated_at"),
                 "url": r.get("html_url")} for r in self.runs[:8]]
        ok_runs = [r for r in self.runs if r.get("conclusion") == "success"]
        last_ok = ok_runs[0].get("run_started_at") or ok_runs[0].get("created_at") if ok_runs else None
        en_curso = next((r for r in runs if r["status"] in ("queued", "in_progress", "waiting", "requested", "pending")), None)
        nxt = now.replace(minute=7, second=0, microsecond=0)
        while nxt <= now or nxt.hour % 2:
            nxt += timedelta(hours=1)
        horas_sin = None
        if last_ok:
            horas_sin = round((now - datetime.fromisoformat(last_ok.replace("Z", "+00:00"))).total_seconds() / 3600, 2)
        cron = {"ultimo_ok": last_ok, "horas_sin_correr": horas_sin, "proximo": iso(nxt), "en_curso": en_curso,
                "atrasado": horas_sin is None or horas_sin > 2.5, "runs": runs}

        # estrategias desde el snapshot mas reciente (0 creditos)
        snap = self.fresh if (self.fresh and (not self.snapshot or self.fresh["ts_utc"] >= self.snapshot.get("ts_utc", ""))) else self.snapshot
        estrategias, ev_tab, snap_info = None, None, None
        if snap:
            evs = snap.get("events", [])
            estrategias = S.compute_all(evs, now)
            ev_tab = {"riesgo": S.riesgo(evs), "combinada": S.combinada(evs)}
            lus = [e.get("last_update") for e in evs if e.get("last_update")]
            snap_info = {"ts": snap.get("ts_utc"), "fuente": snap.get("fuente", "cron"), "eventos": len(evs),
                         "last_update": max(lus) if lus else None, "historica_min": 30,
                         "edad_min": round((now - datetime.fromisoformat(snap["ts_utc"])).total_seconds() / 60, 1)}

        personal = self.pers.get("apuestas", [])
        decid = [p for p in personal if p.get("resultado") in ("ganada", "perdida")]
        voids = [p for p in personal if p.get("resultado") in ("void", "nula")]
        pnl_real = 0
        for p in decid:
            st = f(p.get("stake"))
            pnl_real += st * (f(p.get("cuota_tomada")) - 1) if p["resultado"] == "ganada" else -st
        gan = sum(1 for p in decid if p["resultado"] == "ganada")
        apostado = sum(f(p.get("stake")) for p in decid)

        def p_esp(p):   # prob Shin esperada al tomar (0-1)
            v = p.get("p_shin_esperada")
            if v in (None, ""):
                v = f(p.get("prob")) / 100 if p.get("prob") not in (None, "") else None
            return None if v is None else f(v)
        y = lambda p: 1 if p["resultado"] == "ganada" else 0
        bp = [(p_esp(p) - y(p)) ** 2 for p in decid if p_esp(p) is not None]
        bm = [(f(p.get("p_cierre")) - y(p)) ** 2 for p in decid if p.get("p_cierre") not in (None, "")]
        probs = [p_esp(p) for p in decid if p_esp(p) is not None]
        clv_r = [f(p.get("clv_cierre", p.get("clv_pct"))) for p in personal
                 if p.get("clv_cierre", p.get("clv_pct")) not in (None, "")]
        # exposicion por partido (pendientes), regla 8 % de la banca
        expo = {}
        for p in personal:
            if p.get("resultado", "pendiente") != "pendiente":
                continue
            for eid in str(p.get("event_id", "")).split("+"):
                if eid:
                    e = expo.setdefault(eid, {"event_id": eid, "evento": p.get("evento"), "stake": 0})
                    e["stake"] += f(p.get("stake"))
        expo_alerta = [dict(e, pct=round(100 * e["stake"] / BANCA, 1)) for e in expo.values() if e["stake"] > 0.08 * BANCA]
        personal_res = {"total": len(personal), "cerradas": len(decid), "void": len(voids),
                        "pendientes": sum(1 for p in personal if p.get("resultado", "pendiente") == "pendiente"),
                        "ganadas": gan, "pnl": int(pnl_real), "apostado": int(apostado),
                        "acierto": round(100 * gan / len(decid), 1) if decid else None,
                        "prob_esperada": round(100 * sum(probs) / len(probs), 1) if probs else None,
                        "clv": round(sum(clv_r) / len(clv_r), 2) if clv_r else None, "clv_n": len(clv_r),
                        "brier": round(sum(bp) / len(bp), 4) if bp else None, "brier_n": len(bp),
                        "brier_mercado": round(sum(bm) / len(bm), 4) if bm else None, "brier_mercado_n": len(bm),
                        "roi_volumen": round(100 * pnl_real / apostado, 2) if apostado else None,
                        "roi_banca": round(100 * pnl_real / BANCA, 2),
                        "exposicion": {k: v["stake"] for k, v in expo.items()},
                        "expo_alerta": expo_alerta, "expo_max": 0.08 * BANCA}

        # comparativa del simulador (sim_estrategias.csv): E1, Familia Value (dedup), E5
        def resumen(rk, k, nombre, cap):
            cl = [f(r.get("clv_pct")) for r in rk if r.get("clv_pct") not in (None, "")]
            evs = [f(r.get("ev_pct")) for r in rk if r.get("ev_pct") not in (None, "")]
            return {"k": k, "nombre": nombre, "n": len(rk), "hoy": sum(1 for r in rk if r.get("fecha_co") == today),
                    "cap": cap, "abiertas": sum(1 for r in rk if r.get("estado") == "ABIERTA"),
                    "clv": round(sum(cl) / len(cl), 2) if cl else None, "clv_n": len(cl),
                    "clv_pos": round(100 * sum(1 for c in cl if c > 0) / len(cl)) if cl else None,
                    "ev": round(sum(evs) / len(evs), 2) if evs else None}
        sim_cmp = [resumen([r for r in self.sim if r.get("estrategia") == "E1"], "E1", "Arbitraje V4", 4)]
        vrows, vseen = [], set()
        for r in self.sim:
            if r.get("estrategia") in S.VALUE and r.get("event_id") not in vseen:
                vseen.add(r.get("event_id")); vrows.append(r)
        fam = resumen(vrows, "VALUE", "Familia Value (dedup)", 14)
        fam["regimenes"] = [resumen([r for r in vrows if r.get("estrategia") == k], k, S.STRATS[k]["nombre"],
                                    S.STRATS[k]["max_dia"]) for k in S.VALUE]
        sim_cmp.append(fam)
        e5 = resumen([r for r in self.sim if r.get("estrategia") == "E5"], "E5", "Combinada +EV", 2)
        e5["solo_sim"] = True
        sim_cmp.append(e5)
        sim_clv_n = sum(x["clv_n"] for x in sim_cmp)
        validacion = {"real_n": len(decid), "sim_n": sim_clv_n, "hitos": [50, 200]}

        cr = self.credits.get("remaining")
        return {
            "server_ts": iso(now), "hoy": today, "hora_co": now_co.strftime("%H:%M"),
            "sync": {"ok": self.sync_ok, "err": self.sync_err, "cada_s": POLL_SECONDS, "gh_token": bool(GH_TOKEN)},
            "panel": {
                "banca": BANCA, "pnl": profit, "pnl_estresado": stressed, "saldo_estresado": BANCA + stressed,
                "roi_estresado": round(100 * stressed / BANCA, 2), "meta": META_STRESS, "meta_arbs": META_ARBS,
                "progreso": round(min(max(stressed / META_STRESS, 0), 1) * 100, 1),
                "arbs_v4": len(v4), "cerradas_v4": len(cerradas), "pre_v4": len(hist) - len(v4),
                "clv": clv_avg, "clv_n": len(clvs), "drawdown": int(dd), "curva": curve,
                "cupos": cupos, "semaforo": semaforo,
            },
            "hoy_arbs": hoy[::-1], "abiertas": abiertas[::-1], "historial": hist[::-1],
            "cron": cron,
            "creditos": {**self.credits, "minimo": MIN_CREDITS, "bloqueado": cr is not None and cr < MIN_CREDITS},
            "estrategias": estrategias, "ev": ev_tab, "snapshot": snap_info,
            "personal": personal[::-1][:100], "personal_res": personal_res, "simulador": sim_cmp, "validacion": validacion,
            "cooldowns": {"scan": max(0, int(SCAN_COOLDOWN - (time.time() - self.last_scan))),
                          "dispatch": max(0, int(DISPATCH_COOLDOWN - (time.time() - self.last_dispatch)))},
            "alertas": self.alerts[:15],
            "config": {"pin": bool(APP_PIN), "odds": bool(ODDS_API_KEY), "gh_token": bool(GH_TOKEN)},
        }

    def publish(self):
        st = self.build()
        sig = hashlib.sha1(json.dumps({k: v for k, v in st.items() if k not in ("server_ts", "hora_co", "cooldowns")},
                                      sort_keys=True, default=str).encode()).hexdigest()
        with self.cond:
            if sig != self.state.get("_sig"):
                self.version += 1
            st["_sig"], st["version"] = sig, self.version
            self.state = st
            self.cond.notify_all()

    # ---- acciones
    def do_scan(self):
        with self.lock:
            cr = self.credits.get("remaining")
            if not ODDS_API_KEY:
                raise RuntimeError("Falta ODDS_API_KEY en Render")
            if cr is not None and cr < MIN_CREDITS:
                raise RuntimeError(f"Bloqueado: quedan {cr} créditos (mínimo {MIN_CREDITS})")
            wait = SCAN_COOLDOWN - (time.time() - self.last_scan)
            if wait > 0:
                raise RuntimeError(f"Espera {int(wait)} s entre escaneos")
            self.last_scan = time.time()
            evs, rem = odds_scan()
            self.fresh = {"ts_utc": iso(now_utc()), "remaining": rem, "events": evs, "fuente": "manual"}
            self.set_credits(rem, None, "escaneo manual")
            self.alert("info", "Mercado actualizado", f"{len(evs)} eventos · quedan {rem} créditos")
        self.publish()

    def do_dispatch(self):
        with self.lock:
            cr = self.credits.get("remaining")
            if cr is not None and cr < MIN_CREDITS:
                raise RuntimeError(f"Bloqueado: quedan {cr} créditos (mínimo {MIN_CREDITS})")
            wait = DISPATCH_COOLDOWN - (time.time() - self.last_dispatch)
            if wait > 0:
                raise RuntimeError(f"Espera {int(wait // 60)} min {int(wait % 60)} s para otro escaneo manual")
            if any(r["status"] != "completed" for r in self.runs[:3]):
                raise RuntimeError("Ya hay un escaneo en curso")
            self.gh.dispatch()
            self.last_dispatch = time.time()
            self.alert("info", "Escaneo solicitado", "GitHub Actions arrancará en unos segundos")
        self.publish()

    def mark_arb(self, event_id, estado, nota):
        if estado not in ("ejecutada", "pata_sin_cubrir", "no_ejecutada", "borrar"):
            raise ValueError("estado inválido")
        if not any(r.get("event_id") == event_id for r in self.rows):
            raise ValueError("arbitraje no encontrado")

        def mut(d):
            d.setdefault("arbs", {}); d.setdefault("personal", [])
            if estado == "borrar":
                d["arbs"].pop(event_id, None)
            else:
                d["arbs"][event_id] = {"estado": estado, "nota": str(nota or "")[:200], "ts": iso(now_utc())}
            return d
        self.ops = self.gh.update_json("ops.json", mut, f"app: marca {estado}")
        self.publish()

    def personal_upsert(self, item):
        allowed = {"id", "estrategia", "event_id", "evento", "deporte", "sel", "casa", "cuota_sugerida",
                   "cuota_tomada", "stake", "resultado", "commence", "prob", "ev", "nota", "min_cuota",
                   "casa_local", "cuota_local_tomada", "p_shin_esperada"}
        if item.get("resultado") == "nula":
            item["resultado"] = "void"
        it = {k: v for k, v in item.items() if k in allowed}
        if it.get("resultado", "pendiente") not in ("pendiente", "ganada", "perdida", "void", "borrar"):
            raise ValueError("resultado inválido")
        if it.get("cuota_local_tomada") not in (None, ""):
            it["cuota_tomada"] = it["cuota_local_tomada"]
        if "casa_local" in it:
            it["casa_local"] = str(it["casa_local"])[:40]
        if it.get("p_shin_esperada") not in (None, ""):
            ps = float(it["p_shin_esperada"])
            if not 0 < ps < 1:
                raise ValueError("p_shin_esperada debe estar entre 0 y 1")
            it["p_shin_esperada"] = round(ps, 4)
        if "resultado" in it:
            it["y"] = {"ganada": 1, "perdida": 0}.get(it["resultado"])   # resultado binario 1/0
        for k in ("cuota_tomada", "cuota_local_tomada", "stake"):
            if k in it:
                it[k] = float(it[k])
                if it[k] <= 0:
                    raise ValueError(f"{k} debe ser > 0")
        it.setdefault("id", secrets.token_hex(5))

        def mut(d):
            if "apuestas" not in d:   # primera escritura: migra lo que hubiera en ops.json
                d["apuestas"] = list(self.pers.get("apuestas", []))
            lst = d["apuestas"]
            for i, p in enumerate(lst):
                if p.get("id") == it["id"]:
                    if it.get("resultado") == "borrar":
                        lst.pop(i)
                    else:
                        p.update(it); p["actualizado"] = iso(now_utc())
                    return d
            if it.get("resultado") != "borrar":
                it.setdefault("resultado", "pendiente")
                it["ts"] = iso(now_utc())
                lst.append(it)
            return d
        self.pers = self.gh.update_json("mis_personales.json", mut, "app: apuesta personal")
        self.publish()


STORE = Store()


# --------------------------------------------------------------------------- Auth
def make_session():
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(APP_SECRET, exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def valid_session(tok):
    try:
        exp, sig = tok.split(".", 1)
        good = hmac.new(APP_SECRET, exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time()
    except Exception:
        return False


class RateLimit:
    def __init__(self):
        self.hits, self.lock = {}, threading.Lock()

    def allow(self, key, limit, window):
        t = time.time()
        with self.lock:
            q = [x for x in self.hits.get(key, []) if t - x < window]
            ok = len(q) < limit
            if ok:
                q.append(t)
            self.hits[key] = q
            return ok


RL = RateLimit()
MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
        ".json": "application/manifest+json", ".svg": "image/svg+xml", ".png": "image/png",
        ".webmanifest": "application/manifest+json"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # ---- utilidades
    def ip(self):
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

    def authed(self):
        c = self.headers.get("Cookie", "")
        for part in c.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "v4s" and valid_session(v):
                return True
        return False

    def send(self, code, body=b"", ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def body(self):
        return getattr(self, "_json", {})

    def _read_body(self):
        """Siempre consumir el cuerpo: con keep-alive, bytes sin leer corrompen la
        siguiente solicitud de la misma conexion (error 501 'Unsupported method')."""
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20000:
            self.close_connection = True
            raise ValueError("cuerpo demasiado grande")
        raw = self.rfile.read(n) if n else b""
        try:
            self._json = json.loads(raw or b"{}")
        except ValueError:
            self._json = {}

    def static(self, name, cache="no-cache"):
        path = os.path.join(STATIC, name)
        if not os.path.isfile(path):
            return self.send(404, {"error": "no encontrado"})
        with open(path, "rb") as fh:
            data = fh.read()
        self.send(200, data, MIME.get(os.path.splitext(name)[1], "application/octet-stream"),
                  {"Cache-Control": cache})

    # ---- rutas
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/health", "/healthz"):
            return self.send(200, b"OK", "text/plain")
        if p == "/":
            return self.send(302, b"", extra={"Location": "/app"})
        if p == "/app":
            return self.static("index.html")
        if p in ("/sw.js", "/manifest.webmanifest", "/icon.svg", "/icon-192.png", "/icon-512.png"):
            return self.static(p.lstrip("/"), "no-cache" if p == "/sw.js" else "public, max-age=86400")
        if p == "/api/me":
            return self.send(200, {"auth": self.authed(), "pin_configurado": bool(APP_PIN)})
        if not p.startswith("/api/"):
            return self.send(404, {"error": "no encontrado"})
        if not self.authed():
            return self.send(401, {"error": "sesión requerida"})
        if not RL.allow("api:" + self.ip(), 240, 60):
            return self.send(429, {"error": "demasiadas solicitudes"})
        if p == "/api/estado":
            return self.send(200, STORE.state or STORE.build())
        if p == "/api/stream":
            return self.stream()
        return self.send(404, {"error": "no encontrado"})

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True
        sent = -1
        start = time.time()
        try:
            self.wfile.write(b"retry: 3000\n\n")
            while time.time() - start < 600:   # el cliente reconecta solo cada 10 min
                with STORE.cond:
                    if STORE.version == sent:
                        STORE.cond.wait(timeout=15)
                    v, st = STORE.version, STORE.state
                if v != sent and st:
                    st = dict(st, server_ts=iso(now_utc()), cooldowns={
                        "scan": max(0, int(SCAN_COOLDOWN - (time.time() - STORE.last_scan))),
                        "dispatch": max(0, int(DISPATCH_COOLDOWN - (time.time() - STORE.last_dispatch)))})
                    self.wfile.write(b"event: state\ndata: " + json.dumps(st, ensure_ascii=False, default=str).encode() + b"\n\n")
                    sent = v
                else:
                    self.wfile.write(f"event: ping\ndata: {iso(now_utc())}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            self._read_body()
            if p == "/api/login":
                if not APP_PIN:
                    return self.send(503, {"error": "APP_PIN no está configurado en Render"})
                if not RL.allow("login:" + self.ip(), 5, 900):
                    return self.send(429, {"error": "Demasiados intentos. Espera 15 minutos."})
                pin = str(self.body().get("pin", ""))
                if not hmac.compare_digest(pin.encode(), APP_PIN.encode()):
                    return self.send(403, {"error": "PIN incorrecto"})
                secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "") == "https" else ""
                ck = f"v4s={make_session()}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_DAYS * 86400}{secure}"
                return self.send(200, {"ok": True}, extra={"Set-Cookie": ck})
            if p == "/api/logout":
                return self.send(200, {"ok": True}, extra={"Set-Cookie": "v4s=; Path=/; Max-Age=0"})
            if not self.authed():
                return self.send(401, {"error": "sesión requerida"})
            if not RL.allow("post:" + self.ip(), 30, 60):
                return self.send(429, {"error": "demasiadas solicitudes"})
            if p == "/api/scan":
                STORE.do_scan()
                return self.send(200, {"ok": True})
            if p == "/api/dispatch":
                STORE.do_dispatch()
                return self.send(200, {"ok": True})
            if p == "/api/marcar":
                b = self.body()
                STORE.mark_arb(str(b.get("event_id", "")), str(b.get("estado", "")), b.get("nota"))
                return self.send(200, {"ok": True})
            if p == "/api/personal":
                STORE.personal_upsert(self.body())
                return self.send(200, {"ok": True})
            if p == "/api/refrescar":
                threading.Thread(target=STORE.poll, daemon=True).start()
                return self.send(200, {"ok": True})
            return self.send(404, {"error": "no encontrado"})
        except (ValueError, RuntimeError) as e:
            return self.send(400, {"error": clean(e)})
        except requests.RequestException as e:
            return self.send(502, {"error": f"Servicio externo no respondió: {e.__class__.__name__}"})


def serve(port=None):
    threading.Thread(target=STORE.loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", int(port or os.environ.get("PORT", 10000))), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    serve()
