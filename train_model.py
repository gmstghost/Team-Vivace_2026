#!/usr/bin/env python3
"""
몇 분 일찍? — 지연 배율 예측표 학습 + 검증

사용법
  python train_model.py                       # 합성 데이터로 학습 (실제 데이터가 아직 없을 때)
  python train_model.py --trips trips.csv     # 실제 데이터로 학습
  python train_model.py --trips trips.csv --test-from 2024-11-01   # 이 날짜부터는 검증용
  python train_model.py --car-trips data/car_trips.csv   # 자가용만 실제 데이터(TOPIS, build_car_trips.py 결과)

trips.csv 형식 (한 줄 = 버스 또는 자가용 한 번 이동)
  date,depart_hour,route_id,ride_min,precip,snow,temp
  2024-11-28,7.5,143,52,1.2,16.0,-0.8
  - depart_hour : 출발 시각(시). 7시 30분은 7.5
  - route_id    : ROUTES의 id. 자가용 이동은 car (내비 주행 기록, TOPIS 도로 통행속도로 환산한 시간 등)
  - ride_min    : 실제로 걸린 버스(자가용이면 운전) 시간(분)
  - precip      : 그 시간 강수량(mm/h)
  - snow        : 그때 쌓여 있던 눈(cm)  ← 새로 내린 양이 아니라 쌓인 깊이
  - temp        : 기온(°C)

결과
  data/model.json     웹앱이 읽는 예측표 (js/model.js가 사용)
  data/backtest.json  검증 A/B/C 결과 (발표 모드가 사용)

지연 배율 = 실제 버스 시간 / (평소 버스 시간 x 시간대 비율)
예측표   = (출근 시간대 여부, 비, 쌓인 눈, 기온) 칸마다 지연 배율의 50%, 90%, 99% 선
"""
import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

# ─────────────────────────────────────────────────────────────
# ROUTES — 데이터 담당이 실제 값으로 채웁니다. 지금 값은 모두 예시입니다.
#   walk       : 집→정류장 걷기 + 기다리기 + 내려서 걷기 (분)
#   base       : 맑은 날 첫 정류장→마지막 정류장 보통 걸리는 버스 시간 (분)
#   stops      : [정류장 이름, 첫 정류장에서 걸리는 분] 순서대로. 마지막 값은 base와 같게.
#                웹앱은 사용자가 고른 출발·도착 정류장이 이 순서로 들어 있는 노선을 찾고,
#                버스 시간 = base × (도착 분 − 출발 분) / 마지막 분 으로 계산합니다.
#                같은 이름은 같은 정류장으로 봅니다(여러 노선이 지나는 정류장).
#                ※ data/routes.json이 있으면(fetch_routes.py 결과) stops·from·to·type 대신 실제 정류장을 씁니다.
#   api        : fetch_routes.py가 정류장을 받을 노선. {"region": "seoul"|"gyeonggi", "name": "143"}
#                이름이 겹치면 "routeId"도 적습니다(python fetch_routes.py search 143 으로 확인).
#                실제 정류장을 쓸 때 base는 '한 방향(기점→회차) 맑은 날 시간'으로 보고 거리 ÷ AVG_KMH로 추정합니다.
#                직접 잰 값을 쓰려면 base를 고치고 "base_manual": True를 넣으세요.
#                (--trips로 맑은 날 자료가 200건 넘게 있으면 그 자료로 다시 잡습니다)
#   hour_ratio : 출발 시각별 비율 (그 시각에 출발하면 base의 몇 배인가)
#   alt        : 대체 경로(지하철). 도로 정체 영향이 없다고 가정합니다.
#   snow_sens / rain_sens : 합성 데이터를 만들 때만 쓰는 민감도
# ─────────────────────────────────────────────────────────────
ROUTES = [
    {
        "id": "143", "api": {"region": "seoul", "name": "143"}, "type": "간선", "name": "143번", "from": "정릉", "to": "시청",
        "walk": 11, "base": 24,
        "stops": [["정릉", 0], ["돈암동", 4], ["혜화역", 9], ["종로5가", 14], ["종로2가", 19], ["광화문", 22], ["시청", 24]],
        "hour_ratio": {"4": 0.80, "5": 0.82, "6": 0.90, "7": 1.04, "8": 1.12, "9": 1.00, "10": 0.94, "11": 0.92},
        "alt": {"name": "지하철", "ride": 27, "walk": 16},
        "snow_sens": 1.15, "rain_sens": 0.90,
    },
    {
        "id": "470", "api": {"region": "seoul", "name": "470"}, "type": "간선", "name": "470번", "from": "상암", "to": "서울역",
        "walk": 9, "base": 33,
        "stops": [["상암", 0], ["디지털미디어시티", 4], ["신촌", 12], ["서대문", 20], ["광화문", 25], ["시청", 28], ["서울역", 33]],
        "hour_ratio": {"4": 0.80, "5": 0.83, "6": 0.91, "7": 1.05, "8": 1.10, "9": 1.00, "10": 0.95, "11": 0.93},
        "alt": {"name": "지하철", "ride": 31, "walk": 15},
        "snow_sens": 0.85, "rain_sens": 0.80,
    },
    {
        "id": "9401", "api": {"region": "seoul", "name": "9401"}, "type": "광역", "name": "9401번", "from": "서현역", "to": "서울역",
        "walk": 10, "base": 50,
        "stops": [["서현역", 0], ["판교", 12], ["남산", 35], ["명동", 42], ["시청", 46], ["서울역", 50]],
        "hour_ratio": {"4": 0.78, "5": 0.80, "6": 0.92, "7": 1.12, "8": 1.18, "9": 1.02, "10": 0.94, "11": 0.92},
        "alt": {"name": "지하철", "ride": 58, "walk": 14},
        "snow_sens": 1.35, "rain_sens": 1.15,
    },
]

# ─────────────────────────────────────────────────────────────
# CAR — 자가용. 버스와 같은 방식으로 날씨별 지연 배율 예측표를 따로 학습합니다 (route_id "car").
#   웹앱에서는 base·walk 대신 사용자가 넣은 '평소 운전 시간'·'주차·걷기 시간'을 씁니다.
#   여기 base는 합성 데이터를 만들 때만 씁니다.
#   버스와 다른 점: 전용차로가 없어 출근 정체가 더 심하고, 눈길에서 더 느려짐(합성 민감도).
# CAR_CLEAR — 눈이 쌓였거나 추운 날 출발 전 차 눈 치우기·성에 제거 시간 (분, 규칙)
# ─────────────────────────────────────────────────────────────
CAR = {
    "id": "car", "type": "자가용", "name": "자가용", "from": "집", "to": "회사",
    "walk": 5, "base": 35,
    "hour_ratio": {"4": 0.78, "5": 0.80, "6": 0.90, "7": 1.10, "8": 1.22, "9": 1.04, "10": 0.94, "11": 0.92},
    "snow_sens": 1.45, "rain_sens": 1.20,
}
CAR_CLEAR = {"snow": 0.5, "snow_min": 10, "heavy_snow": 5, "heavy_min": 15, "frost_temp": -3, "frost_min": 5}

# 예측표 눈금 (js/model.js는 이 눈금 사이를 선형 보간합니다)
GRID = {
    "precip": [0, 1, 3, 7, 15, 30],          # mm/h
    "snow":   [0, 1, 3, 7, 14, 21, 30],      # cm (쌓인 깊이)
    "temp":   [-12, -4, 0, 4, 12, 28],       # °C
}
QUANTILES = ["0.5", "0.9", "0.99"]
RUSH = (7.0, 9.0)            # 이 시각 사이에 출발하면 '출근 시간대' 표
BANDWIDTH = {"precip": 1.5, "snow": 2.0, "temp": 3.0}   # 칸 주변 자료를 얼마나 넓게 볼지
DEFAULT_WALK = 10       # 따로 학습하지 않은 노선의 걷기·대기 (분)
AVG_KMH = {"광역": 32, "기본": 17}   # base를 비워 둔 실제 노선의 맑은 날 평균 속도 (추정용)
ROUTES_JSON = os.path.join(HERE, "data", "routes.json")
SECTIONS_JSON = os.path.join(HERE, "data", "bus_sections.json")   # build_bus_trips.py가 만드는 구간별 실제 평균 운행시간
SECTION_MIN_COVER = 0.8      # 구간 시간이 있는 구간이 노선의 이 비율보다 적으면 거리 비율로 계산
SECTION_OUTLIER = 4          # 한 구간이 노선 보통 속도로 걸릴 시간의 이 배보다 길면(10분 넘을 때) 이상치로 보고 거리로 채움
SECTION_MAX_SHIFT = 2        # TOPIS 마지막 순서와 routes.json 정류장 수가 이보다 많이 다르면(노선 개편) 쓰지 않음
HABIT_Q = 0.9                # 평소 알람 = 맑은 날 10번 중 9번 안 늦는 여유
BAD_RULE_MIN = 20            # 검증 B(단순 규칙): 눈·비 오면 무조건 20분 일찍
# 실제 데이터에 그 날씨 자료가 적은 칸(예: 눈 온 날이 없는 달)은 합성 예측표(사전값)와 섞음.
#   섞는 비율 = 주변 자료 가중치 합 W ÷ (W + PRIOR_K). 자료가 많으면 실제 값, 없으면 사전값.
PRIOR_K = 200
REAL_MIN_CLEAR = 60          # 실제 데이터로 노선 base·시간대 비율을 다시 잡을 최소 맑은 날 자료 수
REAL_MIN_PER_HOUR = 8        # 그때 한 시간에 필요한 맑은 날 자료 수

# 실제 데이터에 노선 정보가 없을 때 쓰는 기본 시간대 비율
DEFAULT_HOUR_RATIO = {"4": 0.80, "5": 0.82, "6": 0.90, "7": 1.04, "8": 1.12, "9": 1.00, "10": 0.94, "11": 0.92}


def estimate_base(r):
    kmh = AVG_KMH.get(r["type"], AVG_KMH["기본"])
    return max(1.0, round(r["km"] / kmh * 60, 1))


def apply_api_routes(routes, path=ROUTES_JSON):
    """fetch_routes.py가 받은 실제 정류장으로 ROUTES를 덮어쓰고, 나머지 받은 노선(전 노선)을 돌려줌.
    data/routes.json이 없으면 ROUTES의 예시 stops를 한 방향으로 쓰고 빈 목록을 돌려줌."""
    api, links = {}, {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        api, links = data.get("routes", {}), data.get("links", {})
        if api and not all(":" in k for k in api):
            # 이전 fetch_routes.py 형식 (ROUTES id로 저장, 전 노선 없음)
            links = {k: k for k in api}
            for k, a in api.items():
                a.setdefault("no", a["name"][:-1] if a["name"].endswith("번") else a["name"])
    linked = set()
    for r in routes:
        a = api.get(links.get(r["id"], ""))
        if not a or not a.get("dirs"):
            r["dirs"] = [{"name": f"{r['to']} 방면", "stops": r["stops"]}]
            r["km"] = None
            r["base_estimated"] = False
            continue
        linked.add(links[r["id"]])
        for k in ("no", "name", "type", "type_name", "region", "route_id", "from", "to", "km", "dirs"):
            r[k] = a[k]
        r["base_estimated"] = not r.get("base_manual")
        if r["base_estimated"]:
            r["base"] = estimate_base(r)
    extra = []
    for k, a in api.items():
        if k in linked or not a.get("dirs") or not a.get("km"):
            continue
        e = {x: a[x] for x in ("no", "name", "type", "type_name", "region", "route_id", "from", "to", "km", "dirs")}
        e["id"] = k
        e["base"] = estimate_base(e)
        e["base_estimated"] = True
        extra.append(e)
    extra.sort(key=lambda e: (e["region"], e["no"]))
    attach_sections([r for r in routes if r.get("region")] + extra)
    return extra


def attach_sections(routes, path=SECTIONS_JSON):
    """서울 노선에 정류장 구간별 실제 평균 운행시간(TOPIS)을 붙임.
    방향마다 t: 첫 정류장부터 걸리는 누적 초 (정류장 수만큼). 웹앱은 고른 두 정류장 사이 버스 시간을
    base × (t[도착] − t[출발]) ÷ (t_way × 60) 으로 계산 (t_way = 한 방향 평균 운행시간, 분).
    TOPIS 순서 = 서울 버스 API의 seq이고, routes.json의 방향은 그 목록을 회차 정류장에서 나눈 것이라
    방향 d의 k번째 정류장 순서 = 1 + (앞 방향들의 정류장 수 − 1의 합) + k.
    구간 기록이 빠진 곳은 그 노선의 평균 초/km × 거리로 채움. base가 거리 추정이면 t_way로 바꿈
    (--trips 자료가 충분하면 fit_route_baseline이 다시 잡음)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        sections = json.load(f)["routes"]
    used = skipped = outliers = 0
    for r in routes:
        sec = sections.get(str(r.get("route_id"))) if r.get("region") == "seoul" else None
        dirs = r.get("dirs") or []
        if not sec or not dirs:
            continue
        sec = {int(a): float(v) for a, v in sec}
        n = sum(len(d["stops"]) for d in dirs) - (len(dirs) - 1)
        covered = sum(1 for q in range(1, n) if q in sec)
        if abs(n - (max(sec) + 1)) > SECTION_MAX_SHIFT or covered < SECTION_MIN_COVER * (n - 1):
            skipped += 1
            continue
        # (순서, 구간 km) — 방향마다 정류장 사이 거리
        legs = []
        o = 1
        for d in dirs:
            st = d["stops"]
            legs.append([(o + k, max(0.0, float(st[k + 1][1]) - float(st[k][1]))) for k in range(len(st) - 1)])
            o += len(st) - 1
        # 노선의 보통 초/km (구간 초/km의 중앙값). 기록 없는 구간은 이 값 × 거리로 채움
        rates = sorted(sec[q] / k for leg in legs for q, k in leg if q in sec and k >= 0.1)
        per_km = rates[len(rates) // 2] if rates else 120.0
        raw_total = 0.0
        for d, leg in zip(dirs, legs):
            t = [0.0]
            for q, k in leg:
                fill = k * per_km
                v = sec.get(q, fill)
                raw_total += v
                # 한 구간이 10분 넘고 노선 보통 속도의 SECTION_OUTLIER배보다 느리면 이상치
                # (서울 밖 구간·차고지 대기가 한 구간에 몰린 기록) → 거리로 채움
                if v > 600 and v > SECTION_OUTLIER * max(fill, 60.0):
                    v = fill
                    outliers += 1
                t.append(t[-1] + v)
            d["t"] = [int(round(x)) for x in t]
        # t_way는 이상치까지 넣은 TOPIS 한 방향 시간 (build_bus_trips.py의 ride_min 기준과 같게) →
        # 구간 시간 = base × 구간 초 ÷ (t_way × 60) 이 '그 구간 실제 평균 × (학습한 base ÷ TOPIS 한 방향)'이 됨
        r["t_way"] = round(raw_total / len(dirs) / 60, 1)
        if r.get("base_estimated", True):
            r["base"] = max(1.0, r["t_way"])
            r["base_estimated"] = False
        r["base_source"] = "sections"
        used += 1
    print(f"구간 실제 운행시간: 노선 {used:,}개에 붙임 (정류장 순서가 안 맞아 거리로 계산하는 노선 {skipped:,}개, 이상치 구간 {outliers:,}개는 거리로) - {os.path.relpath(path, HERE)}")


def group_tables(model_routes):
    """따로 학습하지 않은 노선이 쓸 예측표: 같은 종류(칩 색) 학습 노선의 평균, 없으면 전체 평균('기본')."""
    def mean(rs):
        table = {band: {q: [round(float(v), 3) for v in np.mean([r["table"][band][q] for r in rs], axis=0)]
                        for q in QUANTILES} for band in ("rush", "other")}
        return {"table": table, "habit_ratio": round(float(np.mean([r["habit_ratio"] for r in rs])), 3),
                "from": [r["id"] for r in rs]}
    groups = {"기본": mean(model_routes)}
    for t in sorted({r["type"] for r in model_routes}):
        groups[t] = mean([r for r in model_routes if r["type"] == t])
    return groups


def compact_dirs(routes):
    """정류장 이름을 한 목록(stop_names)으로 모으고, 방향마다 s: [이름 번호, 위치×100, ...]로 줄임
    (전 노선이면 model.json이 수 MB라서). js/model.js의 dirsOf가 풀어서 씀."""
    names, index = [], {}
    for r in routes:
        out = []
        for d in r["dirs"]:
            flat = []
            for name, pos in d["stops"]:
                if name not in index:
                    index[name] = len(names)
                    names.append(name)
                flat += [index[name], int(round(float(pos) * 100))]
            o = {"name": d["name"], "s": flat}
            if d.get("t"):
                o["t"] = d["t"]   # 첫 정류장부터 누적 초 (구간별 실제 평균 운행시간)
            out.append(o)
        r["dirs"] = out
    return names


# ── js/model.js와 똑같이 동작해야 하는 함수들 ─────────────────
def hour_ratio(route, hour):
    """시간대 비율. 키 h의 값은 h시 30분 값으로 보고 사이를 선형 보간.
    노선 값이 없으면 기본값 (js/model.js의 useModel도 default_hour_ratio로 채움)"""
    table = route.get("hour_ratio") or DEFAULT_HOUR_RATIO
    keys = sorted(int(k) for k in table)
    x = hour - 0.5
    if x <= keys[0]:
        return table[str(keys[0])]
    if x >= keys[-1]:
        return table[str(keys[-1])]
    lo = int(math.floor(x))
    hi = lo + 1
    a = table.get(str(lo), table[str(keys[0])])
    b = table.get(str(hi), a)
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


def synth_trips(rng, n_per_route, realistic=False, date_label="synthetic", routes=None):
    rows = []
    for r in (routes or ROUTES):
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


def fit_route_baseline(route, rows, min_per_hour=30, min_clear=200):
    """실제 데이터: 맑은 날 자료로 base와 hour_ratio를 다시 잡음 (자료가 적으면 기존 값 유지).
    한 시간에 맑은 날 자료가 min_per_hour건보다 적으면 그 시간은 가장 가까운 시간 값으로 채움."""
    clear = [t for t in rows if t["precip"] < 0.1 and t["snow"] < 0.1]
    if len(clear) < min_clear:
        return
    rides = np.array([t["ride_min"] for t in clear])
    hours = np.array([t["depart_hour"] for t in clear])
    base = float(np.median(rides))
    hr = {}
    for h in range(4, 12):
        sel = rides[(hours >= h) & (hours < h + 1)]
        if len(sel) >= min_per_hour:
            hr[str(h)] = round(float(np.median(sel)) / base, 3)
    if len(hr) >= 3:
        for h in range(4, 12):  # 빈 시간은 가장 가까운 값으로
            if str(h) not in hr:
                near = min(hr, key=lambda k: abs(int(k) - h))
                hr[str(h)] = hr[near]
        route["hour_ratio"] = dict(sorted(hr.items(), key=lambda kv: int(kv[0])))
        route["base"] = round(base, 1)
        route["base_estimated"] = False


# ── 학습 ────────────────────────────────────────────────────
def weighted_quantiles(values_sorted, weights_sorted, qs):
    cw = np.cumsum(weights_sorted)
    total = cw[-1]
    out = []
    for q in qs:
        i = int(np.searchsorted(cw, q * total))
        out.append(float(values_sorted[min(i, len(values_sorted) - 1)]))
    return out


def fit_table(precip, snow, temp, ratios, prior=None):
    """칸마다 주변 자료에 가우스 가중치를 주고 가중 분위수를 계산.
    prior(같은 모양의 예측표 {q: 평탄 목록})가 있으면 자료가 적은 칸일수록 prior 쪽으로 섞음."""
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
                near = float(w.sum())
                if near < 5:   # 주변 자료가 너무 적으면 범위를 넓혀서 다시
                    w = np.exp(-0.125 * (dp + ds + dt))
                idx = (ip * nS + is_) * nT + it
                if prior is not None and w.sum() < 1e-6:
                    vals = [prior[q][idx] for q in QUANTILES]
                else:
                    vals = weighted_quantiles(r_sorted, w, qs)
                if prior is not None:
                    a = near / (near + PRIOR_K)
                    vals = [a * v + (1 - a) * prior[q][idx] for q, v in zip(QUANTILES, vals)]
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


def habit_from_table(table, hour, precip, snow, temp, fallback):
    """평소 알람 배율 = 학습한 예측표의 90% 선을 맑은 날 기록(그 시각·기온)마다 읽은 평균.
    맑은 날 기록의 분위수를 따로 구하면, 자료가 적어 사전값과 섞인 예측표와 어긋나서
    맑은 날에도 '평소처럼 나가면 지각 확률'이 10%보다 훨씬 높게 나옴 (예: 143번 42%)."""
    clear = is_clear(precip, snow)
    if clear.sum() < 30:
        return fallback
    rt = {"table": table}
    return float(np.mean([ratio(rt, str(HABIT_Q), h, p, s, t)
                          for h, p, s, t in zip(hour[clear], precip[clear], snow[clear], temp[clear])]))


def train_groups(rows_by_id, routes, priors):
    """실제 데이터: 노선 종류(간선·지선·마을·광역·순환)마다 그 종류 모든 노선의 자료로 예측표를 학습.
    배율 = 걸린 시간 ÷ (그 노선 base × 시간대 비율). base는 실제 자료로 다시 잡은 노선만 씀.
    priors: 종류 → 합성 데이터 예측표 (자료가 없는 날씨 칸에 씀). 결과는 model.json의 groups."""
    by_type = {}
    for r in routes:
        rows = rows_by_id.get(r["id"], [])
        if not rows or r.get("base_estimated", True):
            continue
        b = by_type.setdefault(r["type"], {"ratios": [], "hour": [], "precip": [], "snow": [], "temp": [], "routes": 0})
        b["routes"] += 1
        for t in rows:
            b["ratios"].append(t["ride_min"] / (r["base"] * hour_ratio(r, t["depart_hour"])))
            for k, v in (("hour", "depart_hour"), ("precip", "precip"), ("snow", "snow"), ("temp", "temp")):
                b[k].append(t[v])
    if not by_type:
        return None
    every = {k: sum((b[k] for b in by_type.values()), []) for k in ("ratios", "hour", "precip", "snow", "temp")}
    every["routes"] = sum(b["routes"] for b in by_type.values())
    groups = {}
    for name, b in [("기본", every)] + sorted(by_type.items()):
        if len(b["ratios"]) < 200:
            print(f"  ! {name}: 자료 {len(b['ratios'])}건 — 너무 적어서 기본(전체) 예측표를 씀")
            continue
        a = {k: np.array(b[k]) for k in ("ratios", "hour", "precip", "snow", "temp")}
        prior = priors.get(name) or priors["기본"]
        rush = (a["hour"] >= RUSH[0]) & (a["hour"] < RUSH[1])
        table = {band: fit_table(a["precip"][sel], a["snow"][sel], a["temp"][sel], a["ratios"][sel], prior["table"][band])
                 for band, sel in (("rush", rush), ("other", ~rush))}
        habit = habit_from_table(table, a["hour"], a["precip"], a["snow"], a["temp"], prior["habit_ratio"])
        groups[name] = {"table": table, "habit_ratio": round(habit, 3), "routes": b["routes"],
                        "n_trips": int(len(a["ratios"])), "real": True}
        print(f"  종류 {name}: 노선 {b['routes']:,}개 · 자료 {len(a['ratios']):,}건 · habit_ratio {habit:.3f}")
    return groups


def train(rows_by_route, routes=None, priors=None):
    """priors: 노선 id → 사전 예측표 {band: {q: 목록}} (실제 데이터를 합성 예측표와 섞을 때)"""
    out_routes = []
    for r in (routes or ROUTES):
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

        rush = (hour >= RUSH[0]) & (hour < RUSH[1])
        table = {}
        for band, sel in (("rush", rush), ("other", ~rush)):
            prior = (priors or {}).get(r["id"])
            table[band] = fit_table(precip[sel], snow[sel], temp[sel], ratios[sel], prior[band] if prior else None)
        habit = habit_from_table(table, hour, precip, snow, temp, 1.1)

        route_out = {k: r[k] for k in ("id", "type", "name", "from", "to", "walk", "base", "hour_ratio", "alt", "dirs", "km", "t_way", "base_source") if k in r}
        route_out["base_estimated"] = r.get("base_estimated", False)
        for k in ("type_name", "region", "route_id"):
            if r.get(k):
                route_out[k] = r[k]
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
    # Windows 콘솔(cp949)에 없는 글자(—·×)가 있어도 멈추지 않게
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="몇 분 일찍? 지연 배율 예측표 학습")
    ap.add_argument("--trips", help="실제 이동 기록 CSV (없으면 합성 데이터)")
    ap.add_argument("--test-from", help="이 날짜(YYYY-MM-DD)부터는 검증용으로만 사용")
    ap.add_argument("--car-trips", help="자가용 이동 기록 CSV (build_car_trips.py 결과). 버스와 따로 자가용 예측표를 학습")
    ap.add_argument("--seed", type=int, default=20261212)
    ap.add_argument("--out", default=os.path.join(HERE, "data"))
    args = ap.parse_args()

    extra_routes = apply_api_routes(ROUTES)
    n_linked = sum(1 for r in ROUTES if r.get("region"))
    if extra_routes or n_linked:
        print(f"실제 정류장: 따로 학습하는 노선 {n_linked}개 + 전 노선 {len(extra_routes):,}개 (data/routes.json)")
    else:
        print("정류장: ROUTES의 예시 값 (실제 정류장은 python fetch_routes.py)")
    rng = np.random.default_rng(args.seed)
    synthetic = not args.trips
    if synthetic:
        print("합성 데이터로 학습합니다 (실제 데이터는 --trips trips.csv)")
        train_rows = synth_trips(rng, 30000)
        test_rows = synth_trips(rng, 4000, realistic=True, date_label="synthetic-test")
        # 자가용은 난수를 따로 써서 버스 쪽 결과(검증 숫자)가 바뀌지 않게
        car_rng = np.random.default_rng(args.seed + 1)
        train_rows += synth_trips(car_rng, 30000, routes=[CAR])
        test_rows += synth_trips(car_rng, 4000, realistic=True, date_label="synthetic-test", routes=[CAR])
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
        rows_by_id = {}
        for t in train_rows:
            rows_by_id.setdefault(t["route_id"], []).append(t)
        fit_route_baseline(CAR, rows_by_id.get("car", []))
        # 버스: 노선마다 맑은 날 자료로 base·시간대 비율을 다시 잡음 (전 노선)
        for r in ROUTES + extra_routes:
            fit_route_baseline(r, rows_by_id.get(r["id"], []), REAL_MIN_PER_HOUR, REAL_MIN_CLEAR)
            if r in extra_routes and rows_by_id.get(r["id"]):
                r["n_trips"] = len(rows_by_id[r["id"]])
        n_fit = sum(1 for r in ROUTES + extra_routes if not r.get("base_estimated", True))
        print(f"실제 자료로 맑은 날 버스 시간을 다시 잡은 노선 {n_fit:,}개")
        # 사전값: 지금까지 쓰던 합성 데이터 예측표 (자료에 없는 날씨, 예: 눈)
        prior_rng = np.random.default_rng(args.seed)
        synth_routes = [dict(r, table=None) for r in ROUTES]
        prior_routes = train({r["id"]: v for r in ROUTES
                              for v in [[t for t in synth_trips(prior_rng, 30000, routes=[r])]]}, routes=synth_routes)
        route_priors = {r["id"]: r["table"] for r in prior_routes}
        group_priors = group_tables(prior_routes)

    by_route = lambda rows: {r["id"]: [t for t in rows if t["route_id"] == r["id"]] for r in ROUTES + [CAR]}
    model_routes = train(by_route(train_rows), priors=None if synthetic else route_priors)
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
        # 따로 학습하지 않은 노선(전 노선)에 쓰는 기본값과 종류별 평균 예측표
        "default_walk": DEFAULT_WALK,
        "default_hour_ratio": DEFAULT_HOUR_RATIO,
        "groups": group_tables(model_routes) if synthetic else (train_groups(rows_by_id, ROUTES + extra_routes, group_priors)
                                                                or group_tables(model_routes)),
    }
    if synthetic:
        bt = backtest(model_routes, by_route(test_rows))
    else:
        # 검증: 따로 학습한 노선 + 실제 자료가 있는 전 노선(종류별 예측표)
        test_by_id = {}
        for t in test_rows:
            test_by_id.setdefault(t["route_id"], []).append(t)
        groups = model["groups"]
        bt_routes = list(model_routes)
        for e in extra_routes:
            if test_by_id.get(e["id"]) and not e.get("base_estimated", True):
                g = groups.get(e["type"]) or groups["기본"]
                bt_routes.append(dict(e, table=g["table"], habit_ratio=g["habit_ratio"]))
        bt = backtest(bt_routes, test_by_id)
        bt["n_routes"] = len(bt_routes)
    # 자가용: --car-trips가 있으면 그 파일만, 없으면 버스와 같은 자료(합성 또는 --trips의 route_id car)
    car_meta = {"synthetic": synthetic, "source": model["source"], "period": period}
    if args.car_trips:
        car_rows = [dict(t, route_id="car") for t in read_trips(args.car_trips)]
        print(f"자가용 실제 데이터 {len(car_rows):,}건을 읽었습니다 ({args.car_trips})")
        dates = sorted({t["date"] for t in car_rows})
        cut = args.test_from or (dates[int(len(dates) * 0.8)] if dates else "9999")
        car_train = [t for t in car_rows if t["date"] < cut]
        car_test = [t for t in car_rows if t["date"] >= cut]
        fit_route_baseline(CAR, car_train, min_per_hour=15)   # 맑은 날 자료로 시간대 비율(출근 정체 모양)을 다시 잡음
        car_meta = {"synthetic": False, "source": os.path.basename(args.car_trips), "period": f"{cut} 이후 실제 자가용 기록"}
        side = os.path.splitext(args.car_trips)[0] + ".json"   # build_car_trips.py가 남긴 출처·도로·기간
        if os.path.exists(side):
            with open(side, encoding="utf-8") as f:
                car_meta["info"] = json.load(f)
            car_meta["source"] = car_meta["info"].get("source", car_meta["source"])
    else:
        car_train = [t for t in train_rows if t["route_id"] == "car"]
        car_test = [t for t in test_rows if t["route_id"] == "car"]
        if not synthetic and len(car_train) < 100:
            # 버스만 실제 데이터(--trips)이고 자가용 기록이 없으면, 자가용은 합성 데이터로 (앱에서 자가용이 사라지지 않게)
            car_rng = np.random.default_rng(args.seed + 1)
            car_train = synth_trips(car_rng, 30000, routes=[CAR])
            car_test = synth_trips(car_rng, 4000, realistic=True, date_label="synthetic-test", routes=[CAR])
            car_meta = {"synthetic": True, "source": "합성 데이터",
                        "period": "합성 데이터 (실제 겨울 날씨 비율로 뽑은 검증용 이동 기록)"}
    car = train({"car": car_train}, routes=[CAR])   # 자가용 기록이 100건 안 되면 빈 목록
    if car:
        car = car[0]
        car["clear"] = CAR_CLEAR
        car.update(car_meta)
        model["car"] = car
        bt["car"] = backtest([car], {"car": car_test})
        bt["car"]["period"] = car_meta["period"]
    else:
        print("  자가용 기록이 없어서 자가용 예측표는 만들지 않았습니다 (route_id car)")
    model["stop_names"] = compact_dirs(model_routes + extra_routes)
    model["routes"] = model_routes + extra_routes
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
    if bt.get("car"):
        c = bt["car"]
        print(f"\n자가용 ({model['car']['source']}) — 검증 {c['n_trips']:,}건 · 시간대 비율 {model['car']['hour_ratio']}")
        for m in c["methods"]:
            print(f"  {m['id']} {m['name']:<18} {f(m['late_rate_bad'],1):>7} {f(m['late_rate_severe'],1):>8} {f(m['late_rate_clear'],1):>7}"
                  f"      {f(m['early_min_mild'],0):>8} {f(m['early_min_severe'],0):>8}")
    print(f"\n저장: {os.path.join(args.out, 'model.json')}, backtest.json")


if __name__ == "__main__":
    main()
