#!/usr/bin/env python3
"""
몇 분 일찍? — 지연 배율 예측표 학습 + 검증

사용법
  python train_model.py                       # 합성 데이터로 학습 (실제 데이터가 아직 없을 때)
  python train_model.py --trips trips.csv     # 실제 데이터로 학습
  python train_model.py --trips trips.csv --test-from 2024-11-01   # 이 날짜부터는 검증용

trips.csv 형식 (한 줄 = 버스 한 번 이동)
  date,depart_hour,route_id,ride_min,precip,snow,temp
  2024-11-28,7.5,143,52,1.2,16.0,-0.8
  - depart_hour : 출발 시각(시). 7시 30분은 7.5
  - ride_min    : 실제로 걸린 버스 시간(분)
  - precip      : 그 시간 강수량(mm/h)
  - snow        : 그때 쌓여 있던 눈(cm)  ← 새로 내린 양이 아니라 쌓인 깊이
  - temp        : 기온(°C)

결과
  data/model.json     웹앱이 읽는 예측표 (js/model.js가 사용)
  data/backtest.json  검증 A/B/C 결과 (발표 모드가 사용)

지연 배율 = 실제 버스 시간 / (평소 버스 시간 × 시간대 비율)
예측표   = (출근 시간대 여부, 비, 쌓인 눈, 기온) 칸마다 지연 배율의 50%, 90%, 99% 선
"""
import argparse
import csv
import json
import math
import os
from datetime import datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

# ─────────────────────────────────────────────────────────────
# ROUTES — 데이터 담당이 실제 값으로 채웁니다. 지금 값은 모두 예시입니다.
#   walk       : 집→정류장 걷기 + 기다리기 + 내려서 걷기 (분)
#   base       : 맑은 날 보통 걸리는 버스 시간 (분)
#   hour_ratio : 출발 시각별 비율 (그 시각에 출발하면 base의 몇 배인가)
#   alt        : 대체 경로(지하철). 도로 정체 영향이 없다고 가정합니다.
#   snow_sens / rain_sens : 합성 데이터를 만들 때만 쓰는 민감도
# ─────────────────────────────────────────────────────────────
ROUTES = [
    {
        "id": "143", "type": "간선", "name": "143번", "from": "정릉", "to": "종로",
        "walk": 11, "base": 24,
        "hour_ratio": {"4": 0.80, "5": 0.82, "6": 0.90, "7": 1.04, "8": 1.12, "9": 1.00, "10": 0.94, "11": 0.92},
        "alt": {"name": "지하철", "ride": 27, "walk": 16},
        "snow_sens": 1.15, "rain_sens": 0.90,
    },
    {
        "id": "470", "type": "간선", "name": "470번", "from": "상암", "to": "광화문",
        "walk": 9, "base": 33,
        "hour_ratio": {"4": 0.80, "5": 0.83, "6": 0.91, "7": 1.05, "8": 1.10, "9": 1.00, "10": 0.95, "11": 0.93},
        "alt": {"name": "지하철", "ride": 31, "walk": 15},
        "snow_sens": 0.85, "rain_sens": 0.80,
    },
    {
        "id": "9401", "type": "광역", "name": "9401번", "from": "분당", "to": "서울역",
        "walk": 10, "base": 50,
        "hour_ratio": {"4": 0.78, "5": 0.80, "6": 0.92, "7": 1.12, "8": 1.18, "9": 1.02, "10": 0.94, "11": 0.92},
        "alt": {"name": "지하철", "ride": 58, "walk": 14},
        "snow_sens": 1.35, "rain_sens": 1.15,
    },
]

# 예측표 눈금 (js/model.js는 이 눈금 사이를 선형 보간합니다)
GRID = {
    "precip": [0, 1, 3, 7, 15, 30],          # mm/h
    "snow":   [0, 1, 3, 7, 14, 21, 30],      # cm (쌓인 깊이)
    "temp":   [-12, -4, 0, 4, 12, 28],       # °C
}
QUANTILES = ["0.5", "0.9", "0.99"]
RUSH = (7.0, 9.0)            # 이 시각 사이에 출발하면 '출근 시간대' 표
BANDWIDTH = {"precip": 1.5, "snow": 2.0, "temp": 3.0}   # 칸 주변 자료를 얼마나 넓게 볼지
HABIT_Q = 0.9                # 평소 알람 = 맑은 날 10번 중 9번 안 늦는 여유
BAD_RULE_MIN = 20            # 검증 B(단순 규칙): 눈·비 오면 무조건 20분 일찍

# 실제 데이터에 노선 정보가 없을 때 쓰는 기본 시간대 비율
DEFAULT_HOUR_RATIO = {"4": 0.80, "5": 0.82, "6": 0.90, "7": 1.04, "8": 1.12, "9": 1.00, "10": 0.94, "11": 0.92}


# ── js/model.js와 똑같이 동작해야 하는 함수들 ─────────────────
def hour_ratio(route, hour):
    """시간대 비율. 키 h의 값은 h시 30분 값으로 보고 사이를 선형 보간."""
    keys = sorted(int(k) for k in route["hour_ratio"])
    x = hour - 0.5
    if x <= keys[0]:
        return route["hour_ratio"][str(keys[0])]
    if x >= keys[-1]:
        return route["hour_ratio"][str(keys[-1])]
    lo = int(math.floor(x))
    hi = lo + 1
    a = route["hour_ratio"].get(str(lo), route["hour_ratio"][str(keys[0])])
    b = route["hour_ratio"].get(str(hi), a)
    t = x - lo
    return a + (b - a) * t


def rush_weight(hour):
    """출근 시간대 표를 얼마나 쓸지(0~1). 경계에서 30분 동안 부드럽게 바뀜."""
    lo, hi = RUSH
    if hour < lo - 0.5 or hour > hi + 0.5:
        return 0.0
    if hour < lo:
        return (hour - (lo - 0.5)) / 0.5
    if hour > hi:
        return ((hi + 0.5) - hour) / 0.5
    return 1.0


def _axis(grid, v):
    if v <= grid[0]:
        return 0, 0, 0.0
    if v >= grid[-1]:
        n = len(grid) - 1
        return n, n, 0.0
    for i in range(len(grid) - 1):
        if grid[i] <= v <= grid[i + 1]:
            return i, i + 1, (v - grid[i]) / (grid[i + 1] - grid[i])
    raise ValueError(v)


def lookup(table, precip, snow, temp):
    """평탄화된 3차원 표에서 삼선형 보간. index = (ip*nS + is)*nT + it"""
    nS, nT = len(GRID["snow"]), len(GRID["temp"])
    p0, p1, tp = _axis(GRID["precip"], precip)
    s0, s1, ts = _axis(GRID["snow"], snow)
    t0, t1, tt = _axis(GRID["temp"], temp)
    out = 0.0
    for ip, wp in ((p0, 1 - tp), (p1, tp)):
        for is_, ws in ((s0, 1 - ts), (s1, ts)):
            for it, wt in ((t0, 1 - tt), (t1, tt)):
                w = wp * ws * wt
                if w:
                    out += w * table[(ip * nS + is_) * nT + it]
    return out


def ratio(route, q, hour, precip, snow, temp):
    w = rush_weight(hour)
    other = lookup(route["table"]["other"][q], precip, snow, temp)
    if w == 0:
        return other
    rush = lookup(route["table"]["rush"][q], precip, snow, temp)
    return other + (rush - other) * w


# ── 합성 데이터 ──────────────────────────────────────────────
def true_log_ratio_params(route, hour, precip, snow, temp):
    """합성 데이터의 '정답' 분포: log(지연 배율) ~ 정규분포(mu, sigma)"""
    amp = np.where((hour >= RUSH[0]) & (hour < RUSH[1]), 1.25, 1.0)
    ice = np.where((snow > 0.5) & (temp < -3), 0.06, 0.0)
    mu = amp * (0.024 * route["snow_sens"] * snow + 0.014 * route["rain_sens"] * precip) + ice
    sigma = 0.075 + 0.007 * route["snow_sens"] * snow + 0.004 * precip
    return mu, sigma


def synth_weather(rng, n, realistic=False):
    """realistic=False: 표의 모든 칸을 배울 수 있게 넓게 뽑음 / True: 실제 겨울처럼 대부분 맑음"""
    if realistic:
        snowy = rng.random(n) < 0.12
        rainy = (~snowy) & (rng.random(n) < 0.18)
        snow = np.where(snowy, rng.gamma(1.6, 5.0, n), 0.0)
        precip = np.where(snowy, rng.gamma(1.2, 0.8, n), np.where(rainy, rng.gamma(1.1, 3.5, n), 0.0))
        temp = np.where(snowy, rng.uniform(-10, 1.5, n), rng.uniform(-12, 14, n))
    else:
        snow = np.where(rng.random(n) < 0.55, 0.0, rng.uniform(0, 32, n))
        precip = np.where(rng.random(n) < 0.5, 0.0, np.minimum(rng.exponential(6, n), 35))
        temp = np.where(snow > 0, rng.uniform(-14, 2, n), rng.uniform(-12, 30, n))
    return np.round(precip, 1), np.round(snow, 1), np.round(temp, 1)


def synth_trips(rng, n_per_route, realistic=False, date_label="synthetic"):
    rows = []
    for r in ROUTES:
        precip, snow, temp = synth_weather(rng, n_per_route, realistic)
        hour = rng.uniform(5.0, 10.5, n_per_route)
        mu, sigma = true_log_ratio_params(r, hour, precip, snow, temp)
        ratio_true = np.exp(mu + sigma * rng.standard_normal(n_per_route))
        hr = np.array([hour_ratio(r, h) for h in hour])
        ride = r["base"] * hr * ratio_true
        for i in range(n_per_route):
            rows.append({
                "date": date_label, "depart_hour": float(hour[i]), "route_id": r["id"],
                "ride_min": float(ride[i]), "precip": float(precip[i]),
                "snow": float(snow[i]), "temp": float(temp[i]),
            })
    return rows


# ── 실제 데이터 ──────────────────────────────────────────────
def read_trips(path):
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                rows.append({
                    "date": row["date"].strip(),
                    "depart_hour": float(row["depart_hour"]),
                    "route_id": row["route_id"].strip(),
                    "ride_min": float(row["ride_min"]),
                    "precip": float(row.get("precip") or 0),
                    "snow": float(row.get("snow") or 0),
                    "temp": float(row.get("temp") or 0),
                })
            except (KeyError, ValueError):
                continue  # 빈 칸이나 잘못된 줄은 건너뜀
    return rows


def is_clear(precip, snow):
    return (precip < 0.1) & (snow < 0.1)


def is_bad(precip, snow):
    return (snow >= 1) | (precip >= 3)


def is_severe(precip, snow):
    return (snow >= 7) | (precip >= 10)


def fit_route_baseline(route, rows):
    """실제 데이터: 맑은 날 자료로 base와 hour_ratio를 다시 잡음 (자료가 적으면 기존 값 유지)."""
    clear = [t for t in rows if t["precip"] < 0.1 and t["snow"] < 0.1]
    if len(clear) < 200:
        return
    rides = np.array([t["ride_min"] for t in clear])
    hours = np.array([t["depart_hour"] for t in clear])
    base = float(np.median(rides))
    hr = {}
    for h in range(4, 12):
        sel = rides[(hours >= h) & (hours < h + 1)]
        if len(sel) >= 30:
            hr[str(h)] = round(float(np.median(sel)) / base, 3)
    if len(hr) >= 3:
        for h in range(4, 12):  # 빈 시간은 가장 가까운 값으로
            if str(h) not in hr:
                near = min(hr, key=lambda k: abs(int(k) - h))
                hr[str(h)] = hr[near]
        route["hour_ratio"] = dict(sorted(hr.items(), key=lambda kv: int(kv[0])))
        route["base"] = round(base, 1)


# ── 학습 ────────────────────────────────────────────────────
def weighted_quantiles(values_sorted, weights_sorted, qs):
    cw = np.cumsum(weights_sorted)
    total = cw[-1]
    out = []
    for q in qs:
        i = int(np.searchsorted(cw, q * total))
        out.append(float(values_sorted[min(i, len(values_sorted) - 1)]))
    return out


def fit_table(precip, snow, temp, ratios):
    """칸마다 주변 자료에 가우스 가중치를 주고 가중 분위수를 계산."""
    order = np.argsort(ratios)
    r_sorted = ratios[order]
    p, s, t = precip[order], snow[order], temp[order]
    nP, nS, nT = len(GRID["precip"]), len(GRID["snow"]), len(GRID["temp"])
    tables = {q: np.zeros((nP, nS, nT)) for q in QUANTILES}
    qs = [float(q) for q in QUANTILES]
    for ip, gp in enumerate(GRID["precip"]):
        dp = ((p - gp) / BANDWIDTH["precip"]) ** 2
        for is_, gs in enumerate(GRID["snow"]):
            ds = ((s - gs) / BANDWIDTH["snow"]) ** 2
            for it, gt in enumerate(GRID["temp"]):
                dt = ((t - gt) / BANDWIDTH["temp"]) ** 2
                w = np.exp(-0.5 * (dp + ds + dt))
                if w.sum() < 5:   # 주변 자료가 너무 적으면 범위를 넓혀서 다시
                    w = np.exp(-0.125 * (dp + ds + dt))
                vals = weighted_quantiles(r_sorted, w, qs)
                for q, v in zip(QUANTILES, vals):
                    tables[q][ip, is_, it] = v
    # 안 늦는 쪽으로 다듬기: 눈·비가 많아질수록 배율이 줄지 않게, 50% ≤ 90% ≤ 99%
    for q in QUANTILES:
        a = tables[q]
        a[:] = np.maximum.accumulate(a, axis=0)
        a[:] = np.maximum.accumulate(a, axis=1)
    tables["0.9"] = np.maximum(tables["0.9"], tables["0.5"])
    tables["0.99"] = np.maximum(tables["0.99"], tables["0.9"])
    return {q: [round(float(v), 3) for v in tables[q].ravel()] for q in QUANTILES}


def train(rows_by_route):
    out_routes = []
    for r in ROUTES:
        rows = rows_by_route.get(r["id"], [])
        if len(rows) < 100:
            print(f"  ! {r['id']}: 자료 {len(rows)}건 — 너무 적어서 건너뜀")
            continue
        hour = np.array([t["depart_hour"] for t in rows])
        precip = np.array([t["precip"] for t in rows])
        snow = np.array([t["snow"] for t in rows])
        temp = np.array([t["temp"] for t in rows])
        ride = np.array([t["ride_min"] for t in rows])
        hr = np.array([hour_ratio(r, h) for h in hour])
        ratios = ride / (r["base"] * hr)

        clear = is_clear(precip, snow)
        habit = float(np.quantile(ratios[clear], HABIT_Q)) if clear.sum() >= 30 else 1.1
        rush = (hour >= RUSH[0]) & (hour < RUSH[1])
        table = {}
        for band, sel in (("rush", rush), ("other", ~rush)):
            table[band] = fit_table(precip[sel], snow[sel], temp[sel], ratios[sel])

        route_out = {k: r[k] for k in ("id", "type", "name", "from", "to", "walk", "base", "hour_ratio", "alt")}
        route_out["habit_ratio"] = round(habit, 3)
        route_out["n_trips"] = int(len(rows))
        route_out["table"] = table
        out_routes.append(route_out)
        print(f"  {r['id']}: 자료 {len(rows):,}건 · habit_ratio {habit:.3f}")
    return out_routes


# ── 검증 A/B/C ──────────────────────────────────────────────
def backtest(model_routes, rows_by_route):
    """이동 한 번마다 '버스 시간으로 잡아 둔 여유'와 '실제 걸린 시간'을 비교.
    A: 평소 알람 고정   B: 눈·비 오면 20분 일찍   C: AI (90% 선)"""
    res = {k: {"late": [], "allow": [], "bad": [], "severe": []} for k in "ABC"}
    for r in model_routes:
        for t in rows_by_route.get(r["id"], []):
            hr = hour_ratio(r, t["depart_hour"])
            habit = r["base"] * hr * r["habit_ratio"]
            bad = bool(is_bad(t["precip"], t["snow"]))
            severe = bool(is_severe(t["precip"], t["snow"]))
            ai = r["base"] * hr * ratio(r, "0.9", t["depart_hour"], t["precip"], t["snow"], t["temp"])
            if abs(ai - habit) < 3 or ai < habit:   # 3분 미만 차이·늦추기는 기본 설정에서 평소 알람
                ai = habit
            allow = {"A": habit, "B": habit + (BAD_RULE_MIN if bad else 0), "C": ai}
            for k in "ABC":
                a = round(allow[k])
                res[k]["late"].append(t["ride_min"] > a)
                res[k]["allow"].append(a - round(habit))
                res[k]["bad"].append(bad)
                res[k]["severe"].append(severe)
    names = {"A": "평소 알람 그대로", "B": f"눈·비 오면 {BAD_RULE_MIN}분 일찍", "C": "몇 분 일찍? (AI)"}
    mean = lambda a, sel, nd: round(float(a[sel].mean()), nd) if sel.any() else None
    methods = []
    for k in "ABC":
        late = np.array(res[k]["late"])
        allow = np.array(res[k]["allow"])
        bad = np.array(res[k]["bad"])
        severe = np.array(res[k]["severe"])
        mild = bad & ~severe
        methods.append({
            "id": k, "name": names[k],
            "late_rate_bad": mean(late, bad, 3),
            "late_rate_severe": mean(late, severe, 3),
            "late_rate_clear": mean(late, ~bad, 3),
            "early_min_bad": mean(allow, bad, 1),
            "early_min_mild": mean(allow, mild, 1),
            "early_min_severe": mean(allow, severe, 1),
            "early_min_clear": mean(allow, ~bad, 1),
        })
    a = res["A"]
    return {"n_trips": len(a["late"]), "n_bad": int(np.sum(a["bad"])), "n_severe": int(np.sum(a["severe"])),
            "bad_rule": "눈 1cm 이상 쌓였거나 시간당 비 3mm 이상",
            "severe_rule": "눈 7cm 이상 쌓였거나 시간당 비 10mm 이상",
            "methods": methods}


def main():
    ap = argparse.ArgumentParser(description="몇 분 일찍? 지연 배율 예측표 학습")
    ap.add_argument("--trips", help="실제 이동 기록 CSV (없으면 합성 데이터)")
    ap.add_argument("--test-from", help="이 날짜(YYYY-MM-DD)부터는 검증용으로만 사용")
    ap.add_argument("--seed", type=int, default=20261212)
    ap.add_argument("--out", default=os.path.join(HERE, "data"))
    args = ap.parse_args()

    rng = np.random.default_rng(args.seed)
    synthetic = not args.trips
    if synthetic:
        print("합성 데이터로 학습합니다 (실제 데이터는 --trips trips.csv)")
        train_rows = synth_trips(rng, 30000)
        test_rows = synth_trips(rng, 4000, realistic=True, date_label="synthetic-test")
        period = "합성 데이터 (실제 겨울 날씨 비율로 뽑은 검증용 이동 기록)"
    else:
        rows = read_trips(args.trips)
        print(f"실제 데이터 {len(rows):,}건을 읽었습니다")
        cut = args.test_from
        if not cut:  # 따로 정하지 않으면 날짜순 마지막 20%를 검증용으로
            dates = sorted({t["date"] for t in rows})
            cut = dates[int(len(dates) * 0.8)] if dates else "9999"
        train_rows = [t for t in rows if t["date"] < cut]
        test_rows = [t for t in rows if t["date"] >= cut]
        period = f"{cut} 이후 실제 이동 기록"
        for r in ROUTES:
            fit_route_baseline(r, [t for t in train_rows if t["route_id"] == r["id"]])

    by_route = lambda rows: {r["id"]: [t for t in rows if t["route_id"] == r["id"]] for r in ROUTES}
    model_routes = train(by_route(train_rows))
    if not model_routes:
        raise SystemExit("학습할 자료가 없습니다. trips.csv의 route_id가 ROUTES의 id와 같은지 확인하세요.")

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    model = {
        "version": datetime.now().strftime("%Y%m%d-%H%M") + ("-synthetic" if synthetic else ""),
        "synthetic": synthetic,
        "source": "합성 데이터" if synthetic else os.path.basename(args.trips),
        "trained_at": now,
        "quantiles": QUANTILES,
        "grid": GRID,
        "rush": list(RUSH),
        "habit_q": HABIT_Q,
        "habit_ratio": round(float(np.mean([r["habit_ratio"] for r in model_routes])), 3),
        "routes": model_routes,
    }
    bt = backtest(model_routes, by_route(test_rows))
    bt.update({"synthetic": synthetic, "period": period, "created_at": now, "model_version": model["version"]})

    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "model.json"), "w", encoding="utf-8") as f:
        json.dump(model, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(args.out, "backtest.json"), "w", encoding="utf-8") as f:
        json.dump(bt, f, ensure_ascii=False, indent=2)

    print(f"\n검증 결과 — 이동 {bt['n_trips']:,}건 (눈·비 {bt['n_bad']:,}건, 그중 큰 눈·비 {bt['n_severe']:,}건)")
    print("  방법                    지각률: 눈·비 / 큰 눈·비 / 맑음     평균 몇 분 일찍: 약한 눈·비 / 큰 눈·비")
    f = lambda v, pct: "-" if v is None else (f"{v:.1%}" if pct else f"{v:+.1f}분")
    for m in bt["methods"]:
        print(f"  {m['id']} {m['name']:<18} {f(m['late_rate_bad'],1):>7} {f(m['late_rate_severe'],1):>8} {f(m['late_rate_clear'],1):>7}"
              f"      {f(m['early_min_mild'],0):>8} {f(m['early_min_severe'],0):>8}")
    print(f"\n저장: {os.path.join(args.out, 'model.json')}, backtest.json")


if __name__ == "__main__":
    main()
