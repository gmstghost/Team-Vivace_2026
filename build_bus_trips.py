#!/usr/bin/env python3
"""
몇 분 일찍? — 서울시 버스 구간별 평균 운행시간(TOPIS) + 기상청 ASOS 날씨 → 버스 학습 자료(data/bus_trips.csv)

파일 받기 (서울 열린데이터광장 data.seoul.go.kr)
  - '서울시 노선별 정류장 구간별 평균 운행시간 정보' (OA-21217)
      최근 30일치는 CSV 한 장, 그 전은 월별 zip(tpss_route_section_speedh_YYYYMM.zip).
      눈 예측을 하려면 겨울(12~2월) 파일을 꼭 넣으세요.
  - '서울시 노선마스터 정보' (OA-21230)  ← 노선 이름·종류 (없어도 됨)
  data/ 아래 아무 곳에 두고 파일이나 폴더를 넘기면 됩니다.

사용법
  python build_bus_trips.py "data/서울시 노선별 정류장 구간별 평균 운행시간 정보.csv"
  python build_bus_trips.py data/topis_bus                     # 폴더 안의 csv·zip 전부
  python build_bus_trips.py data/topis_bus --weather-csv asos.csv  # 날씨를 API 대신 파일로

날씨: build_car_trips.py와 같습니다 (KMA_KEY → 기상청 ASOS, --weather-csv → 파일,
      둘 다 없으면 키 없이 받는 Open-Meteo 과거 날씨(재분석 값)로 대신함).

만드는 규칙
  - 파일의 '운행시간_07시'는 07:00~08:00에 그 구간을 지난 버스들의 평균 시간(초)입니다.
  - 구간마다 기준 시간 = 하루 평균 운행시간들의 중앙값.
  - 노선·날짜·시간마다  배율 = (그 시간에 지난 구간들의 시간 합) ÷ (같은 구간들의 기준 시간 합).
    그 시간에 기록이 있는 구간이 노선 전체(기준 시간 기준)의 절반이 안 되면 버립니다.
  - ride_min = 노선 한 방향 기준 시간 × 배율.  한 방향 = 전체 구간 기준 시간 합 ÷ 방향 수(data/routes.json, 없으면 2).
    train_model.py가 맑은 날 자료로 base·시간대 비율을 다시 잡으므로, 중요한 건 '날씨·시간대에 따라 몇 배인가'입니다.
  - 버스 한 대 한 대가 아니라 한 시간 평균이라, 실제 버스마다의 들쭉날쭉함은 이보다 큽니다.
  - route_id: train_model.py의 ROUTES와 이어진 노선은 그 id(143 등), 나머지는 seoul:<노선ID> (data/routes.json 키와 같음).

결과
  data/bus_trips.csv   train_model.py의 trips.csv 형식
  data/bus_trips.json  출처·기간·노선 수
  data/bus_sections.json  노선별 정류장 구간 평균 운행시간 (웹앱의 구간 버스 시간)
  다음: python train_model.py --trips data/bus_trips.csv
"""
import argparse
import csv
import io
import json
import os
import statistics
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from build_car_trips import OPEN_METEO_SRC, load_weather_api, load_weather_csv, load_weather_openmeteo, weather_for  # noqa: E402  같은 날씨 처리

ROUTES_JSON = os.path.join(HERE, "data", "routes.json")
MIN_COVER = 0.5          # 그 시간에 기록 있는 구간이 노선의 이 비율보다 적으면 버림
RATIO_RANGE = (0.4, 4)   # 이 밖의 배율은 기록 오류로 보고 버림

# 열 이름 (공백·밑줄을 뺀 이름으로 비교)
COLS = {"date": ["기준날짜", "기준일자", "날짜", "일자"], "route": ["노선id", "노선아이디"],
        "from": ["출발정류장id"], "to": ["도착정류장id"], "day": ["운행시간"],
        "fseq": ["출발정류장순서"], "tseq": ["도착정류장순서"]}
MASTER = {"route": ["노선id"], "name": ["노선명칭", "노선명"], "type": ["노선유형"]}


def norm(s):
    return str(s).replace(" ", "").replace("_", "").replace("﻿", "").strip().lower()


def text_stream(raw_open):
    """utf-8로 읽어 보고 안 되면 cp949 (열린데이터광장 CSV는 보통 cp949)"""
    with raw_open() as fh:
        head = fh.read(1 << 16)
    try:
        head.decode("utf-8")
        enc = "utf-8-sig"
    except UnicodeDecodeError:
        enc = "cp949"
    return io.TextIOWrapper(raw_open(), encoding=enc, errors="replace", newline="")


def iter_files(paths):
    """(이름, 바이너리 여는 함수) — csv와 zip 안의 csv"""
    for p in paths:
        if os.path.isdir(p):
            yield from iter_files(sorted(os.path.join(p, n) for n in os.listdir(p)))
        elif p.lower().endswith(".csv"):
            yield p, (lambda p=p: open(p, "rb"))
        elif p.lower().endswith(".zip"):
            z = zipfile.ZipFile(p)
            for n in z.namelist():
                if n.lower().endswith(".csv"):
                    yield f"{p}!{n}", (lambda z=z, n=n: z.open(n))


def column_map(header, cols):
    h = [norm(x) for x in header]
    out = {}
    for key, cands in cols.items():
        out[key] = next((h.index(c) for c in cands if c in h), None)
    return out


def section_rows(files, seqs=None):
    """구간 파일의 줄마다 (date, route, from, to, day, hours[24]) — 구간 파일이 아니면 건너뜀.
    seqs(dict)를 주면 (route, from, to) → Counter{(출발 순서, 도착 순서): 줄 수}를 채움"""
    for name, opener in files:
        f = text_stream(opener)
        r = csv.reader(f)
        header = next(r, [])
        cm = column_map(header, COLS)
        hcols = {}
        for i, x in enumerate(header):
            n = norm(x)
            if n.startswith("운행시간") and n.endswith("시") and n[4:-1].isdigit():
                hcols[int(n[4:-1])] = i
        if None in (cm["date"], cm["route"], cm["from"], cm["to"]) or len(hcols) < 24:
            f.close()
            continue
        print(f"  읽는 중: {name}")
        for row in r:
            try:
                d = row[cm["date"]].strip().replace("-", "")
                hours = [float(row[hcols[h]] or 0) for h in range(24)]
                day = float(row[cm["day"]] or 0) if cm["day"] is not None else 0.0
            except (ValueError, IndexError):
                continue
            if seqs is not None and cm["fseq"] is not None and cm["tseq"] is not None:
                try:
                    sq = (int(row[cm["fseq"]]), int(row[cm["tseq"]]))
                    seqs.setdefault((row[cm["route"]].strip(), row[cm["from"]].strip(), row[cm["to"]].strip()), Counter())[sq] += 1
                except (ValueError, IndexError):
                    pass
            yield f"{d[:4]}-{d[4:6]}-{d[6:8]}", row[cm["route"]].strip(), row[cm["from"]].strip(), row[cm["to"]].strip(), day, hours
        f.close()


def read_master(files):
    """노선마스터: 노선ID → (이름, 유형)"""
    out = {}
    for name, opener in files:
        f = text_stream(opener)
        r = csv.reader(f)
        cm = column_map(next(r, []), MASTER)
        if cm["route"] is None or cm["name"] is None or cm["type"] is None:
            f.close()
            continue
        for row in r:
            if len(row) > max(cm.values()):
                out[row[cm["route"]].strip()] = (row[cm["name"]].strip(), row[cm["type"]].strip())
        f.close()
    return out


def write_sections(ref, seqs, path):
    """노선마다 정류장 구간별 실제 평균 운행시간(초) → data/bus_sections.json.
    train_model.py가 data/routes.json의 정류장 순서에 맞춰 붙이고, 웹앱(js/model.js)이
    고른 두 정류장 사이 버스 시간을 이 구간 시간의 합으로 계산함(거리 비율 대신)."""
    by_route = defaultdict(dict)
    for (route, a, b), sec in ref.items():
        c = seqs.get((route, a, b))
        if not c:
            continue
        (fs, ts), _ = c.most_common(1)[0]
        if ts != fs + 1:
            continue
        cur = by_route[route].get(fs)
        if cur is None or sec < cur:   # 같은 순서에 두 구간(노선 개편)이면 짧은 쪽
            by_route[route][fs] = round(sec, 1)
    out = {
        "source": "서울시 노선별 정류장 구간별 평균 운행시간 (TOPIS, OA-21217)",
        "value": "구간(출발 순서 → 다음 순서)마다 일별 평균 운행시간의 중앙값, 초",
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        # 노선 ID → [[출발 정류장 순서, 초], ...]  (순서는 서울 버스 API getStaionByRoute의 seq와 같음)
        "routes": {r: [[fs, v[fs]] for fs in sorted(v)] for r, v in sorted(by_route.items())},
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"  구간 시간: 노선 {len(out['routes']):,}개 · 구간 {sum(len(v) for v in out['routes'].values()):,}개 → {path}")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="서울시 버스 구간별 운행시간 + ASOS 날씨 → data/bus_trips.csv")
    ap.add_argument("paths", nargs="+", help="구간별 평균 운행시간 CSV·zip 또는 폴더 (노선마스터 CSV도 같이 넣어도 됨)")
    ap.add_argument("--hours", default="4-11", help="남길 시간 범위 (기본 4-11, 웹앱이 쓰는 시간대)")
    ap.add_argument("--weather-csv", help="기상자료개방포털 ASOS 시간 자료 CSV (없으면 API)")
    ap.add_argument("--out", default=os.path.join(HERE, "data", "bus_trips.csv"))
    args = ap.parse_args()
    h0, h1 = (int(x) for x in args.hours.split("-"))
    paths = list(args.paths)
    files = list(iter_files(paths))
    master = read_master(files)
    if not master:   # 같은 폴더(또는 data/)의 노선마스터
        files_m = list(iter_files([os.path.join(HERE, "data")]))
        master = read_master([f for f in files_m if "마스터" in f[0]])

    # 1) 구간마다 기준 시간 (하루 평균 운행시간들의 중앙값)
    print("1/2 구간 기준 시간")
    daily = defaultdict(list)
    seqs = {}
    for date, route, a, b, day, hours in section_rows(files, seqs):
        if day <= 0:
            nz = [x for x in hours if x > 0]
            day = sum(nz) / len(nz) if nz else 0
        if day > 0:
            daily[(route, a, b)].append(day)
    if not daily:
        raise SystemExit("구간별 운행시간 파일을 못 찾았어요 (머리글에 기준_날짜·노선_ID·출발_정류장_ID·운행시간_00시~23시가 있어야 함)")
    ref = {k: statistics.median(v) for k, v in daily.items()}
    del daily
    write_sections(ref, seqs, os.path.join(os.path.dirname(os.path.abspath(args.out)), "bus_sections.json"))
    route_ref = defaultdict(float)
    for (route, _, _), v in ref.items():
        route_ref[route] += v

    # 2) 노선·날짜·시간마다 배율
    print("2/2 노선·시간별 배율")
    acc = defaultdict(lambda: [0.0, 0.0])   # (route, date, h) → [시간 합, 기준 합]
    for date, route, a, b, _, hours in section_rows(files):
        r0 = ref.get((route, a, b))
        if not r0:
            continue
        for h in range(h0, h1 + 1):
            t = hours[h]
            if t > 0:
                c = acc[(route, date, h)]
                c[0] += t
                c[1] += r0

    # routes.json: 방향 수, ROUTES와 이어진 노선 id
    ndirs, link_id = {}, {}
    if os.path.exists(ROUTES_JSON):
        with open(ROUTES_JSON, encoding="utf-8") as f:
            rj = json.load(f)
        for k, v in rj.get("routes", {}).items():
            if k.startswith("seoul:") and v.get("dirs"):
                ndirs[k[6:]] = len(v["dirs"])
        for rid, k in rj.get("links", {}).items():
            if k.startswith("seoul:"):
                link_id[k[6:]] = rid

    cells, dropped = {}, 0
    for (route, date, h), (t, r0) in acc.items():
        if r0 < MIN_COVER * route_ref[route]:
            dropped += 1
            continue
        ratio = t / r0
        if not RATIO_RANGE[0] <= ratio <= RATIO_RANGE[1]:
            dropped += 1
            continue
        one_way = route_ref[route] / 60 / ndirs.get(route, 2)
        cells[(route, date, h)] = one_way * ratio
    if not cells:
        raise SystemExit("쓸 수 있는 시간이 없어요 (노선마다 기록 있는 구간이 너무 적음)")
    dates = sorted({d for _, d, _ in cells})
    routes = sorted({r for r, _, _ in cells})
    print(f"노선 {len(routes):,}개 · {dates[0]} ~ {dates[-1]} ({len(dates)}일) · 시간 {len(cells):,}칸 (버린 칸 {dropped:,})")

    # 날씨
    if args.weather_csv:
        wx = load_weather_csv(args.weather_csv)
        wsrc = "기상청 ASOS 서울(108) 시간자료 (기상자료개방포털)"
    else:
        key = os.environ.get("KMA_KEY") or os.environ.get("DATA_GO_KR_KEY")
        days = dates + [(datetime.fromisoformat(dates[-1]) + timedelta(days=1)).date().isoformat()]
        if key:
            wx = load_weather_api(days, key)
            wsrc = "기상청 ASOS 서울(108) 시간자료 API"
        else:
            print("! 기상청 키(KMA_KEY)가 없어서 Open-Meteo 과거 날씨(재분석 값)를 씁니다. 키가 생기면 다시 만드세요.")
            wx = load_weather_openmeteo(days)
            wsrc = OPEN_METEO_SRC

    rows, no_wx = [], 0
    for (route, date, h), ride in sorted(cells.items()):
        w = weather_for(wx, date, h)
        if not w:
            no_wx += 1
            continue
        rows.append({"date": date, "depart_hour": h + 0.5, "route_id": link_id.get(route, f"seoul:{route}"),
                     "ride_min": round(ride, 2), "precip": round(w["precip"], 1),
                     "snow": round(w["snow"], 1), "temp": round(w["temp"], 1)})
    if no_wx:
        print(f"! 날씨가 없는 {no_wx:,}칸은 뺐어요")
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "depart_hour", "route_id", "ride_min", "precip", "snow", "temp"])
        w.writeheader()
        w.writerows(rows)

    types = defaultdict(int)
    for r in routes:
        types[master.get(r, ("", "?"))[1] or "?"] += 1
    meta = {
        "source": "서울시 노선별 정류장 구간별 평균 운행시간 (TOPIS)",
        "weather": wsrc,
        "routes": len(routes),
        "route_types": dict(sorted(types.items(), key=lambda kv: -kv[1])),
        "linked": sorted(set(link_id.get(r) for r in routes) - {None}),
        "period": f"{min(r['date'] for r in rows)} ~ {max(r['date'] for r in rows)}" if rows else "",
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    with open(os.path.splitext(args.out)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    snowy = sum(1 for r in rows if r["snow"] >= 1)
    rainy = sum(1 for r in rows if r["precip"] >= 1)
    print(f"저장: {args.out}  {len(rows):,}건 (눈 쌓인 시간 {snowy:,} · 비 1mm 이상 {rainy:,})")
    print(f"  train_model.py ROUTES와 이어진 노선: {', '.join(meta['linked']) or '없음'}")
    if snowy < 30:
        print("! 눈 쌓인 시간이 적어요. 겨울(12~2월) 월별 파일(tpss_route_section_speedh_YYYYMM.zip)을 더 넣으세요.")
    print("다음: python train_model.py --trips " + os.path.relpath(args.out, HERE))


if __name__ == "__main__":
    main()
