"""Motor de estrategias sobre el payload h2h (formato compacto del snapshot).

Todo es determinista y sin parametros ajustados a resultados (anti-overfit):
los umbrales son exactamente los definidos por Miguel / comite.
"""
from datetime import datetime, timezone
from itertools import combinations

BANCA = 60000
MIN_BOOKS = 6
SHARP_BOOKS = ("pinnacle",)
EXCHANGES = ("betfair", "matchbook", "smarkets", "betdaq")

STRATS = {
    "E1": {"nombre": "Arbitraje V4", "desc": "Margen 1.5–5.0%, 1.5–12 h, máx 4/día", "max_dia": 4, "familia": "E1"},
    "E2": {"nombre": "Value · Favoritos", "desc": "Cuota 1.35–1.95, 1–8 h, EV Shin ≥ 1.5%, prob ≥ 52%", "max_dia": 5, "familia": "VALUE"},
    "E3": {"nombre": "Value · Core", "desc": "Cuota 1.95–3.20, 1–8 h, EV Shin ≥ 2.5%", "max_dia": 5, "familia": "VALUE"},
    "E4": {"nombre": "Value · Sniper soft", "desc": "Cuota 1.50–2.80, 1–6 h, brecha Shin ≥ 3.5% (solo casas soft)", "max_dia": 4, "familia": "VALUE"},
    "E5": {"nombre": "Combinada +EV", "desc": "2 patas Value (E2/E3), EV Shin compuesto ≥ 4%, $1.000 · Solo simulación", "max_dia": 2, "familia": "E5", "solo_sim": True},
}
VALUE = ("E2", "E3", "E4")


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
    """Metodo de Shin (1993), Python puro: z = proporcion de dinero informado.
    p_i = (sqrt(z^2 + 4(1-z) q_i^2 / B) - z) / (2(1-z)), con z tal que sum(p_i) = 1."""
    q = [1.0 / c for c in cuotas]
    B = sum(q)
    if B <= 1.0:              # sin margen: no hay nada que quitar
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


def _hours_to(ev, now):
    try:
        c = datetime.fromisoformat(ev["commence"].replace("Z", "+00:00"))
        return (c - now).total_seconds() / 3600
    except Exception:
        return None


def _is_pin(book):
    return any(s in book.lower() for s in SHARP_BOOKS)


def _is_soft(book):
    b = book.lower()
    return not _is_pin(b) and not any(x in b for x in EXCHANGES)


def kelly_stake(p, cuota, frac=0.25, tope=0.03, banca=BANCA):
    k = ((cuota * p) - 1.0) / (cuota - 1.0) if cuota > 1 else 0
    return max(1000, int(round((banca * min(max(k * frac, 0.0), tope)) / 500) * 500))


def _pin_line(books):
    pin = next((v for b, v in books.items() if _is_pin(b)), None)
    return pin if pin and len(pin) >= 2 else None


def fair_probs(books, metodo="shin"):
    """Prob justa vs Pinnacle (Shin por defecto; None si Pinnacle no cotiza)."""
    pin = _pin_line(books)
    if not pin:
        return None
    names = list(pin.keys())
    f = devig_shin if metodo == "shin" else devig_power
    return dict(zip(names, f([pin[n] for n in names])))


def singles(events, now=None):
    """Una fila por (evento, resultado): mejor cuota, prob Shin (principal) y Power (stress-test)."""
    now = now or datetime.now(timezone.utc)
    out = []
    for ev in events:
        books = ev.get("books", {})
        if len(books) < MIN_BOOKS:
            continue
        h = _hours_to(ev, now)
        if h is None or h <= 0:
            continue
        pin = _pin_line(books)
        if not pin:
            continue
        names = list(pin.keys())
        shin = dict(zip(names, devig_shin([pin[n] for n in names])))
        powr = dict(zip(names, devig_power([pin[n] for n in names])))
        for n in names:
            best, best_book, best_soft, best_soft_book = 0, "", 0, ""
            for b, odds in books.items():
                p = odds.get(n)
                if not p:
                    continue
                if p > best:
                    best, best_book = p, b
                if _is_soft(b) and p > best_soft:
                    best_soft, best_soft_book = p, b
            ps, pp = shin[n], powr[n]
            out.append({
                "event_id": ev["id"], "evento": f"{ev['home']} vs {ev['away']}", "deporte": ev.get("sport", ""),
                "sport_key": ev.get("sport_key", ""), "commence": ev.get("commence"), "horas": round(h, 2),
                "last_update": ev.get("last_update"),
                "sel": n, "cuota": best, "casa": best_book, "p_fair": ps, "p_power": pp, "fair_odd": round(1 / ps, 3),
                "ev": round((ps * best - 1) * 100, 2), "ev_power": round((pp * best - 1) * 100, 2),
                "cuota_soft": best_soft, "casa_soft": best_soft_book,
                "gap_soft": round((ps * best_soft - 1) * 100, 2) if best_soft else None,
                "gap_soft_power": round((pp * best_soft - 1) * 100, 2) if best_soft else None,
                "n_casas": len(books),
            })
    return out


def valida(p, ev_min):
    """Senal valida solo si EV Shin >= umbral y EV Power > 0 (stress-test)."""
    return p["ev"] >= ev_min and p["ev_power"] > 0


def min_ejecutable(p_fair, colchon=0.015):
    """Cuota minima ejecutable con Shin: (1 / p_shin) * 1.015."""
    return round((1.0 / p_fair) * (1 + colchon), 3) if p_fair else None


def _decorate(p, estrategia):
    d = dict(p)
    d["estrategia"] = estrategia
    d["familia"] = STRATS.get(estrategia, {}).get("familia", estrategia)
    d["prob"] = round(p["p_fair"] * 100, 1)
    d["prob_power"] = round(p["p_power"] * 100, 1)
    d["stake"] = kelly_stake(p["p_fair"], p["cuota"])
    d["ganancia"] = int(d["stake"] * (p["cuota"] - 1))
    d["min_cuota"] = min_ejecutable(p["p_fair"])
    return d


def arbs_v4(events, now=None):
    now = now or datetime.now(timezone.utc)
    out = []
    for ev in events:
        books = ev.get("books", {})
        if len(books) < MIN_BOOKS:
            continue
        h = _hours_to(ev, now)
        if h is None or not (1.5 <= h <= 12.0):
            continue
        best = {}
        for b, odds in books.items():
            if len(odds) != 2:
                continue
            for n, p in odds.items():
                if n not in best or p > best[n][0]:
                    best[n] = (p, b)
        if len(best) != 2:
            continue
        (s1, (c1, b1)), (s2, (c2, b2)) = list(best.items())
        if b1 == b2:
            continue
        inv = 1 / c1 + 1 / c2
        if inv >= 1:
            continue
        m = (1 / inv - 1) * 100
        if not (1.5 <= m <= 5.0):
            continue
        p1, p2 = (1 / c1) / inv, (1 / c2) / inv
        tot = min(15000 / p1, 15000 / p2)
        r = lambda v: max(500, int(round(v / 500) * 500))
        st1, st2 = r(tot * p1), r(tot * p2)
        net = int(min(st1 * c1, st2 * c2) - (st1 + st2))
        if net <= 0:
            continue
        tf = 1.25 if 3.0 <= h <= 10.0 else 1.0
        out.append({
            "estrategia": "E1", "familia": "E1", "event_id": ev["id"], "evento": f"{ev['home']} vs {ev['away']}",
            "deporte": ev.get("sport", ""), "commence": ev.get("commence"), "horas": round(h, 2),
            "last_update": ev.get("last_update"),
            "casa_1": b1, "sel_1": s1, "cuota_1": c1, "stake_1": st1,
            "casa_2": b2, "sel_2": s2, "cuota_2": c2, "stake_2": st2,
            "margen": round(m, 2), "ganancia": net, "score": round(m * tf * min(len(books) / 10, 1.5), 3),
        })
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def _uniq(lst):
    seen, res = set(), []
    for x in lst:
        if x["event_id"] not in seen:
            seen.add(x["event_id"]); res.append(x)
    return res


def compute_all(events, now=None):
    now = now or datetime.now(timezone.utc)
    s = singles(events, now)
    cand = []
    for p in s:
        if 1.35 <= p["cuota"] <= 1.95 and 1 <= p["horas"] <= 8 and p["p_fair"] >= 0.52 and valida(p, 1.5):
            cand.append(_decorate(p, "E2"))
        if 1.95 <= p["cuota"] <= 3.20 and 1 <= p["horas"] <= 8 and valida(p, 2.5):
            cand.append(_decorate(p, "E3"))
        if (p["cuota_soft"] and 1.50 <= p["cuota_soft"] <= 2.80 and 1 <= p["horas"] <= 6
                and (p["gap_soft"] or 0) >= 3.5 and (p["gap_soft_power"] or 0) > 0):
            q = dict(p, cuota=p["cuota_soft"], casa=p["casa_soft"], ev=p["gap_soft"], ev_power=p["gap_soft_power"])
            cand.append(_decorate(q, "E4"))
    # Familia Value: un partido solo una vez, en el regimen donde tiene mayor EV
    value = _uniq(sorted(cand, key=lambda x: -x["ev"]))
    reg = {k: [x for x in value if x["estrategia"] == k] for k in VALUE}

    pool = [x for x in value if x["estrategia"] in ("E2", "E3")][:12]
    combos = []
    for a, b in combinations(pool, 2):
        evc = ((a["p_fair"] * a["cuota"]) * (b["p_fair"] * b["cuota"]) - 1) * 100
        evp = ((a["p_power"] * a["cuota"]) * (b["p_power"] * b["cuota"]) - 1) * 100
        if evc >= 4.0 and evp > 0:
            cc = round(a["cuota"] * b["cuota"], 2)
            combos.append({"estrategia": "E5", "familia": "E5", "solo_sim": True, "patas": [a, b], "cuota": cc,
                           "prob": round(a["p_fair"] * b["p_fair"] * 100, 1), "ev": round(evc, 2), "ev_power": round(evp, 2),
                           "stake": 1000, "ganancia": int(1000 * (cc - 1)),
                           "min_cuota": min_ejecutable(a["p_fair"] * b["p_fair"]),
                           "commence": min(a["commence"], b["commence"]),
                           "horas": min(a["horas"], b["horas"])})
    combos.sort(key=lambda x: -x["ev"])
    e5, used = [], set()
    for c in combos:  # combinadas sin repetir patas
        ids = {c["patas"][0]["event_id"], c["patas"][1]["event_id"]}
        if ids & used:
            continue
        used |= ids; e5.append(c)

    e1 = arbs_v4(events, now)
    regimen = {x["event_id"]: x["estrategia"] for x in value}
    elig = [_decorate(p, "TOP") for p in s if valida(p, 1.5) and 1.0 <= p["horas"] <= 10]
    for t in elig:
        t["encaja"] = [regimen[t["event_id"]]] if t["event_id"] in regimen else []
    top_ev = _uniq(sorted(elig, key=lambda x: (-x["ev"], -x["p_fair"])))[:10]
    top_prob = _uniq(sorted(elig, key=lambda x: (-x["p_fair"], -x["ev"])))[:10]
    return {
        "E1": e1[:4], "E2": reg["E2"][:5], "E3": reg["E3"][:5], "E4": reg["E4"][:4], "E5": e5[:2],
        "VALUE": value[:14], "top10": top_ev, "top10_prob": top_prob,
        "meta": {k: v for k, v in STRATS.items()},
    }


def bot_style(events, min_odd, max_odd, min_ev=2.0):
    """Misma logica que scan_ev_picks() del bot: Devig Dual (Shin principal + filtro Power),
    referencia Pinnacle o consenso si Pinnacle no cotiza."""
    picks = []
    now = datetime.now(timezone.utc)
    for ev in events:
        books = ev.get("books", {})
        if len(books) < 6:
            continue
        h = _hours_to(ev, now)
        if h is None or h <= 0:      # nunca cuotas en vivo: el evento ya empezo
            continue
        prices, best, pin = {}, {}, {}
        for b, odds in books.items():
            for n, p in odds.items():
                prices.setdefault(n, []).append(p)
                if "pinnacle" in b.lower():
                    pin[n] = p
                if n not in best or p > best[n][0]:
                    best[n] = (p, b)
        if len(prices) < 2:
            continue
        names = list(prices.keys())
        use_pin = len(pin) == len(names)
        ref = [pin[n] for n in names] if use_pin else [sum(prices[n]) / len(prices[n]) for n in names]
        fair = dict(zip(names, devig_shin(ref)))
        fpow = dict(zip(names, devig_power(ref)))
        top = None
        for n, (c, b) in best.items():
            evp = (fair[n] * c - 1) * 100
            evw = (fpow[n] * c - 1) * 100
            if min_odd <= c <= max_odd and evp >= min_ev and evw > 0:
                it = {"event_id": ev["id"], "evento": f"{ev['home']} vs {ev['away']}", "deporte": ev.get("sport", ""),
                      "commence": ev.get("commence"), "sel": n, "cuota": c, "casa": b, "p_fair": fair[n],
                      "p_power": fpow[n], "prob": round(fair[n] * 100, 1), "ev": round(evp, 1),
                      "ev_power": round(evw, 1), "ref": "Pinnacle" if use_pin else "Consenso"}
                if not top or it["ev"] > top["ev"]:
                    top = it
        if top:
            picks.append(top)
    picks.sort(key=lambda x: x["ev"], reverse=True)
    return picks


def riesgo(events):
    out = []
    for p in bot_style(events, 2.10, 4.50, 2.0)[:3]:
        d = dict(p); d["stake"] = kelly_stake(p["p_fair"], p["cuota"]); d["ganancia"] = int(d["stake"] * (p["cuota"] - 1))
        d["min_cuota"] = min_ejecutable(p["p_fair"])
        out.append(d)
    return out


def combinada(events):
    ps = bot_style(events, 1.60, 2.50, 2.0)
    if len(ps) < 2:
        return None
    a, b = ps[0], ps[1]
    cc = round(a["cuota"] * b["cuota"], 2)
    return {"patas": [a, b], "cuota": cc, "prob": round(a["p_fair"] * b["p_fair"] * 100, 1),
            "ev": round(((a["p_fair"] * a["cuota"]) * (b["p_fair"] * b["cuota"]) - 1) * 100, 1),
            "stake": 1000, "ganancia": int(1000 * (cc - 1))}
