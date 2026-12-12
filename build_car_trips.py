#!/usr/bin/env python3
"""
몇 분 일찍? — 서울시 TOPIS 차량통행속도 + 기상청 ASOS 날씨 → 자가용 학습 자료(data/car_trips.csv)

TOPIS 파일 받기
  서울 열린데이터광장(data.seoul.go.kr)에서 '서울시 차량통행속도'를 검색해 월별 파일(xlsx/csv/zip)을 받습니다.
  겨울(눈 오는 날)이 들어간 달을 꼭 넣으세요. 여러 달을 한꺼번에 넣어도 됩니다. 예: data/topis/ 폴더에 모아 두기

사용법
  python build_car_trips.py data/topis --road 도산대로 --road 테헤란로     # 출근길 도로 이름(일부만 맞아도 됨)
  python build_car_trips.py data/topis --link 1220003800 --link 1220003900  # 링크 ID로 정확히
  python build_car_trips.py data/topis --road 강남대로 --dir 상행             # 방향 열이 있으면 방향도 고르기
  python build_car_trips.py data/topis --list-roads                          # 파일에 있는 도로 이름 보기
  python build_car_trips.py data/topis --road 강남대로 --weather-csv asos.csv  # 날씨를 API 대신 파일로

날씨 (둘 중 하나)
  1) 기상청 ASOS 시간자료 API (기본): fetch_forecast.py와 같은 키 KMA_KEY(없으면 DATA_GO_KR_KEY).
     포털에서 '기상청_지상(종관, ASOS) 시간자료 조회서비스'를 활용 신청해야 합니다. 받은 값은 data/asos_108.json에 모아 둡니다.
  2) 기상자료개방포털(data.kma.go.kr) → 종관기상관측(ASOS) → 시간 자료 → 서울(108)에서 받은 CSV (--weather-csv)

만드는 규칙
  - 출근길 시간(분) = 고른 링크마다 거리 ÷ 그 시간 속도 의 합. 속도가 빈 링크가 있으면 나머지로 비례해서 채우고,
    빈 거리가 전체의 30%를 넘으면 그 시간은 버립니다. 거리 열이 없으면 --km(출근길 길이) ÷ 평균 속도.
  - '07시' 열은 07:00~08:00 속도로 봅니다(출발 시각 7.5). 파일 설명이 다르면 --hour-label end.
  - 날씨: 07:00~08:00 출발이면 강수는 08시 관측(07~08시 1시간 강수), 쌓인 눈·기온은 07시 관측.
  - 웹앱이 쓰는 시간대만 남깁니다(기본 5~11시 출발).
  - 웹앱은 사용자가 넣은 평소 운전 시간을 쓰므로, 여기 시간의 절대값보다 '날씨·시간대에 따라 몇 배가 되는가'가 중요합니다.

결과
  data/car_trips.csv   train_model.py의 trips.csv 형식 (route_id = car)
  data/car_trips.json  출처·도로·기간 (train_model.py가 model.json에 적고, 앱의 모델 정보에 나옴)
  다음: python train_model.py --car-trips data/car_trips.csv
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fetch_forecast import ASOS_URL, call, to_number  # noqa: E402  같은 키·같은 호출 방식

ASOS_CACHE = os.path.join(HERE, "data", "asos_108.json")
MAX_GAP = 0.30   # 속도가 빈 거리가 이보다 많으면 그 시간은 버림

# 열 이름 후보 (공백·괄호를 뺀 소문자로 비교)
COLS = {
    "date": ["일자", "날짜", "기준일자", "조사일자", "date"],
    "link": ["링크아이디", "링크id", "linkid", "link_id", "링크번호", "링크"],
    "road": ["도로명", "도로", "roadname", "road_name"],
    "dist": ["거리", "구간거리", "링크길이", "길이", "distance", "거리m", "거리km"],
    "dir": ["방향", "진행방향", "direction"],
    "from": ["시점명", "시점", "기점명"],
    "to": ["종점명", "종점"],
    "hour": ["시간", "시간대", "시각", "hour"],         # 세로(긴) 형식일 때
    "speed": ["속도", "통행속도", "평균속도", "speed"],  # 세로(긴) 형식일 때
}
HOUR_COL = re.compile(r"^(\d{1,2})시?$")


def norm(s):
    return re.sub(r"[\s()\[\]_·.]", "", str(s or "")).lower()


# ── 파일 읽기 ───────────────────────────────────────────────
def iter_tables(paths):
    """(이름, 행 목록) — xlsx 시트마다, csv마다, zip 안의 파일마다"""
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += sorted(os.path.join(p, f) for f in os.listdir(p))
        else:
            files.append(p)
    for f in files:
        low = f.lower()
        if low.endswith(".zip"):
            with zipfile.ZipFile(f) as z:
                for m in z.namelist():
                    if m.lower().endswith((".csv", ".xlsx")):
                        yield from read_blob(f + "/" + m, z.read(m))
        elif low.endswith((".csv", ".xlsx")):
            with open(f, "rb") as fh:
                yield from read_blob(f, fh.read())


def read_blob(name, data):
    if name.lower().endswith(".xlsx"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        for ws in wb.worksheets:
            yield f"{name}[{ws.title}]", ws.iter_rows(values_only=True)
        return
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SystemExit(f"{name}: 글자 인코딩을 알 수 없어요 (utf-8, cp949 아님)")
    yield name, csv.reader(io.StringIO(text))


def find_header(rows):
    """앞쪽 15줄 안에서 날짜 열이 있는 줄을 머리글로 봄. (머리글, 나머지 행 iterator)"""
    it = iter(rows)
    for _ in range(15):
        row = next(it, None)
        if row is None:
            break
        names = [norm(c) for c in row]
        if any(n in COLS["date"] for n in names):
            return list(row), it
    return None, it


def map_columns(header):
    names = [norm(c) for c in header]
    col = {}
    for key, cands in COLS.items():
        for c in cands:                       # 후보 순서대로: 정확히 같은 이름 먼저
            if c in names:
                col[key] = names.index(c)
                break
    hours = {}
    for i, h in enumerate(header):
        m = HOUR_COL.match(str(h or "").strip().replace(" ", ""))
        if m and str(h).strip().endswith("시"):
            hours[i] = int(m.group(1))
    return col, hours


def parse_date(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    s = re.sub(r"\D", "", str(v or ""))[:8]
    if len(s) != 8:
        return None
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def num(v):
    try:
        x = float(str(v).replace(",", "").strip())
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def load_speeds(paths, args):
    """{(date, hour): {link: speed}}, {link: {dist, road, dir, name}}"""
    speeds = defaultdict(dict)
    links = {}
    seen_roads = defaultdict(int)
    n_tables = 0
    for name, rows in iter_tables(paths):
        header, it = find_header(rows)
        if not header:
            print(f"  건너뜀 {name}: 날짜 열(일자)을 못 찾았어요", file=sys.stderr)
            continue
        col, hours = map_columns(header)
        wide = bool(hours)
        if not wide and not ("hour" in col and "speed" in col):
            print(f"  건너뜀 {name}: 시간별 속도 열(01시~24시 또는 시간·속도)을 못 찾았어요.\n"
                  f"    머리글: {[h for h in header if h is not None]}", file=sys.stderr)
            continue
        if "link" not in col and "road" not in col:
            print(f"  건너뜀 {name}: 링크 ID나 도로명 열이 없어요. 머리글: {header}", file=sys.stderr)
            continue
        n_tables += 1
        print(f"  읽는 중 {name}  ({'가로' if wide else '세로'} 형식, 열: "
              + ", ".join(f"{k}={header[i]}" for k, i in col.items()) + ")")
        get = lambda row, k: row[col[k]] if k in col and col[k] < len(row) else None
        for row in it:
            if not row:
                continue
            date = parse_date(get(row, "date"))
            if not date:
                continue
            road = str(get(row, "road") or "").strip()
            direction = str(get(row, "dir") or "").strip()
            lid = str(get(row, "link") or "").strip() or f"{road}|{get(row, 'from')}|{get(row, 'to')}|{direction}"
            seen_roads[road] += 1
            if args.list_roads:
                continue
            if args.link and lid not in args.link:
                continue
            if args.road and not any(r in road for r in args.road):
                continue
            if args.dir and args.dir not in direction:
                continue
            if lid not in links:
                links[lid] = {"dist": num(get(row, "dist")), "road": road, "dir": direction,
                              "name": f"{get(row, 'from') or ''}→{get(row, 'to') or ''}"}
            pairs = ((h, row[i] if i < len(row) else None) for i, h in hours.items()) if wide \
                else [(int(num(get(row, "hour")) or 0), get(row, "speed"))]
            for h, v in pairs:
                sp = num(v)
                if sp and sp > 0:
                    if args.hour_label == "end":
                        h -= 1
                    speeds[(date, h % 24)][lid] = sp
    if not n_tables:
        raise SystemExit("읽을 수 있는 TOPIS 파일이 없어요. 파일 위치와 형식을 확인하세요.")
    return speeds, links, seen_roads


# ── 출근길 시간 ─────────────────────────────────────────────
def dist_unit(links):
    """거리 열이 m인지 km인지: 링크 거리 중앙값이 50보다 크면 m로 봄"""
    ds = sorted(l["dist"] for l in links.values() if l["dist"])
    if not ds:
        return None
    return 1000.0 if ds[len(ds) // 2] > 50 else 1.0


def commute_minutes(spd, links, unit, km):
    """한 (날짜, 시간)의 출근길 시간(분). 빈 링크가 많으면 None"""
    if unit:
        total = sum(l["dist"] for l in links.values() if l["dist"]) / unit
        have = [(links[k]["dist"] / unit, v) for k, v in spd.items() if links[k]["dist"]]
        covered = sum(d for d, _ in have)
        if not total or covered < total * (1 - MAX_GAP):
            return None
        t = sum(d / v for d, v in have) * 60 * total / covered
        return t * (km / total if km else 1)
    # 거리 열이 없으면: 평균 속도(조화평균)로 --km을 달림
    if not km or len(spd) < len(links) * (1 - MAX_GAP):
        return None
    hmean = len(spd) / sum(1 / v for v in spd.values())
    return km / hmean * 60


# ── 날씨 ────────────────────────────────────────────────────
def load_weather_csv(path):
    """기상자료개방포털 ASOS 시간 자료 CSV → {'YYYY-MM-DD HH': {rn, dsnw, ta}}"""
    out = {}
    with open(path, "rb") as fh:
        raw = fh.read()
    text = None
    for enc in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            pass
    rows = csv.reader(io.StringIO(text))
    header = [norm(h) for h in next(rows)]

    def idx(*cands):
        for c in cands:
            for i, h in enumerate(header):
                if h.startswith(c):
                    return i
        return None
    i_t, i_rn, i_sn, i_ta = idx("일시", "tm"), idx("강수량", "rn"), idx("적설", "dsnw"), idx("기온", "ta")
    if i_t is None or i_ta is None:
        raise SystemExit(f"{path}: 일시·기온 열을 못 찾았어요. 머리글: {header}")
    for r in rows:
        if len(r) <= i_t:
            continue
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2})", r[i_t].strip())
        if not m:
            continue
        key = f"{m[1]}-{m[2]}-{m[3]} {int(m[4]):02d}"
        val = lambda i: to_number(r[i]) if i is not None and i < len(r) else 0.0
        out[key] = {"rn": val(i_rn), "dsnw": val(i_sn), "ta": num(r[i_ta]) if i_ta < len(r) else None}
    return out


def load_weather_api(dates, key):
    """ASOS 시간자료 API로 필요한 날짜를 받음 (한 번에 최대 31일). 받은 값은 data/asos_108.json에 모아 둠"""
    cache = {}
    if os.path.exists(ASOS_CACHE):
        with open(ASOS_CACHE, encoding="utf-8") as f:
            cache = json.load(f)
    need = sorted({d for d in dates if f"{d} 23" not in cache})
    # 연속된 날짜를 31일씩 묶어서 부름
    chunks, cur = [], []
    for d in need:
        if cur and (datetime.fromisoformat(d) - datetime.fromisoformat(cur[-1])).days != 1 or len(cur) >= 31:
            chunks.append(cur)
            cur = []
        cur.append(d)
    if cur:
        chunks.append(cur)
    for c in chunks:
        a, b = c[0].replace("-", ""), c[-1].replace("-", "")
        print(f"  ASOS 받는 중 {c[0]} ~ {c[-1]}")
        page, got = 1, []
        while True:
            items = call(ASOS_URL, {
                "serviceKey": key, "pageNo": page, "numOfRows": 999, "dataType": "JSON",
                "dataCd": "ASOS", "dateCd": "HR", "stnIds": "108",
                "startDt": a, "startHh": "00", "endDt": b, "endHh": "23",
            })
            got += items
            if len(items) < 999:
                break
            page += 1
        for it in got:
            m = re.match(r"(\d{4}-\d{2}-\d{2}) (\d{2})", str(it.get("tm", "")))
            if m:
                cache[f"{m[1]} {m[2]}"] = {"rn": to_number(it.get("rn")), "dsnw": to_number(it.get("dsnw")),
                                           "ta": num(it.get("ta"))}
        os.makedirs(os.path.dirname(ASOS_CACHE), exist_ok=True)
        with open(ASOS_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    return cache


OPEN_METEO_CACHE = os.path.join(HERE, "data", "openmeteo_seoul.json")
OPEN_METEO_SRC = "Open-Meteo 과거 날씨 (ERA5 재분석, 서울 관측소 좌표) — 키 없이 받는 대체 자료"


def load_weather_openmeteo(dates, lat=37.5714, lon=126.9658):
    """키가 없을 때 대체: Open-Meteo 과거 날씨 API (인증키 불필요).
    관측값이 아니라 재분석 값이라 기상청 ASOS보다 거칠 수 있음(특히 소나기·쌓인 눈). 받은 값은 data/openmeteo_seoul.json에 모아 둠.
    precipitation은 ASOS rn처럼 '그 시각까지 1시간' 합, snow_depth(m)는 cm로 바꿈."""
    import urllib.parse
    import urllib.request
    cache = {}
    if os.path.exists(OPEN_METEO_CACHE):
        with open(OPEN_METEO_CACHE, encoding="utf-8") as f:
            cache = json.load(f)
    need = sorted({d for d in dates if f"{d} 23" not in cache})
    if need:
        # 1년씩 끊어서 부름
        start = datetime.fromisoformat(need[0]).date()
        last = datetime.fromisoformat(need[-1]).date()
        while start <= last:
            end = min(last, start + timedelta(days=365))
            print(f"  Open-Meteo 받는 중 {start} ~ {end}")
            q = urllib.parse.urlencode({
                "latitude": lat, "longitude": lon, "start_date": start.isoformat(), "end_date": end.isoformat(),
                "hourly": "temperature_2m,precipitation,snow_depth", "timezone": "Asia/Seoul"})
            req = urllib.request.Request("https://archive-api.open-meteo.com/v1/archive?" + q,
                                         headers={"User-Agent": "mbi-build-trips"})
            with urllib.request.urlopen(req, timeout=60) as r:
                h = json.load(r)["hourly"]
            for t, ta, rn, sd in zip(h["time"], h["temperature_2m"], h["precipitation"], h["snow_depth"]):
                if ta is not None:
                    cache[f"{t[:10]} {t[11:13]}"] = {"rn": rn or 0.0, "dsnw": round((sd or 0.0) * 100, 1), "ta": ta}
            start = end + timedelta(days=1)
        os.makedirs(os.path.dirname(OPEN_METEO_CACHE), exist_ok=True)
        with open(OPEN_METEO_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
    return cache


def weather_for(wx, date, hour):
    """hour시~hour+1시 출발: 강수는 hour+1시 관측(1시간 강수), 쌓인 눈·기온은 hour시 관측"""
    at = lambda h: wx.get(f"{date} {h:02d}") if h < 24 else wx.get(
        f"{(datetime.fromisoformat(date) + timedelta(days=1)).date()} {h - 24:02d}")
    now, nxt = at(hour), at(hour + 1)
    if not now or now.get("ta") is None:
        return None
    return {"precip": (nxt or now)["rn"] or 0.0, "snow": now["dsnw"] or 0.0, "temp": now["ta"]}


# ── 실행 ────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="TOPIS 차량통행속도 + ASOS 날씨 → data/car_trips.csv")
    ap.add_argument("paths", nargs="+", help="TOPIS 파일(xlsx/csv/zip) 또는 폴더")
    ap.add_argument("--road", action="append", help="출근길 도로 이름(일부만 맞아도 됨). 여러 번 쓸 수 있음")
    ap.add_argument("--link", action="append", help="링크 ID. 여러 번 쓸 수 있음")
    ap.add_argument("--dir", help="방향 열에 들어 있는 글자 (예: 상행, 유입)")
    ap.add_argument("--km", type=float, help="출근길 길이(km). 거리 열이 없으면 꼭 넣기")
    ap.add_argument("--hours", default="5-11", help="남길 출발 시각 범위 (기본 5-11)")
    ap.add_argument("--hour-label", choices=["start", "end"], default="start",
                    help="'07시'가 07~08시면 start(기본), 06~07시면 end")
    ap.add_argument("--weather-csv", help="기상자료개방포털 ASOS 시간 자료 CSV (없으면 API)")
    ap.add_argument("--list-roads", action="store_true", help="파일에 있는 도로 이름만 보여 주고 끝냄")
    ap.add_argument("--out", default=os.path.join(HERE, "data", "car_trips.csv"))
    args = ap.parse_args()

    speeds, links, seen_roads = load_speeds(args.paths, args)
    if args.list_roads:
        print("\n도로 이름 (행 수):")
        for r, n in sorted(seen_roads.items(), key=lambda kv: -kv[1]):
            print(f"  {r or '(빈칸)'}  {n:,}")
        return
    if not (args.road or args.link):
        print("! 출근길 도로를 고르지 않아서 파일의 모든 링크를 한 길로 봅니다 (도시 평균).\n"
              "  내 출근길로 하려면 --road 또는 --link를 넣으세요. 도로 이름은 --list-roads로 볼 수 있어요.")
    if not links:
        raise SystemExit("고른 도로·링크가 파일에 없어요. --list-roads로 이름을 확인하세요.")
    unit = dist_unit(links)
    if not unit and not args.km:
        raise SystemExit("파일에 거리 열이 없어요. --km로 출근길 길이를 넣어 주세요.")

    h0, h1 = (int(x) for x in args.hours.split("-"))
    times = {}
    for (date, h), spd in speeds.items():
        if h0 <= h <= h1:
            t = commute_minutes(spd, links, unit, args.km)
            if t:
                times[(date, h)] = t
    if not times:
        raise SystemExit("출근길 시간을 계산한 칸이 없어요 (속도가 빈 링크가 너무 많음).")
    dates = sorted({d for d, _ in times})
    print(f"출근길: 링크 {len(links):,}개"
          + (f", 길이 {sum(l['dist'] for l in links.values() if l['dist']) / unit:.1f}km" if unit else f", {args.km}km")
          + f" · {dates[0]} ~ {dates[-1]} ({len(dates)}일) · 시간 {len(times):,}칸")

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
    for (date, h), t in sorted(times.items()):
        w = weather_for(wx, date, h)
        if not w:
            no_wx += 1
            continue
        rows.append({"date": date, "depart_hour": h + 0.5, "route_id": "car", "ride_min": round(t, 2),
                     "precip": round(w["precip"], 1), "snow": round(w["snow"], 1), "temp": round(w["temp"], 1)})
    if no_wx:
        print(f"! 날씨가 없는 {no_wx:,}칸은 뺐어요")
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "depart_hour", "route_id", "ride_min", "precip", "snow", "temp"])
        w.writeheader()
        w.writerows(rows)

    roads = sorted({l["road"] for l in links.values() if l["road"]})
    meta = {
        "source": "서울시 TOPIS 차량통행속도",
        "unit_label": "TOPIS 통행속도 기록",
        "weather": wsrc,
        "roads": roads[:20] + ([f"외 {len(roads) - 20}개"] if len(roads) > 20 else []),
        "links": len(links),
        "km": args.km or round(sum(l["dist"] for l in links.values() if l["dist"]) / unit, 2),
        "period": f"{rows[0]['date']} ~ {rows[-1]['date']}" if rows else "",
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    with open(os.path.splitext(args.out)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    snowy = sum(1 for r in rows if r["snow"] >= 1)
    rainy = sum(1 for r in rows if r["precip"] >= 1)
    print(f"저장: {args.out}  {len(rows):,}건 (눈 쌓인 시간 {snowy:,} · 비 1mm 이상 {rainy:,})")
    if snowy < 30:
        print("! 눈 쌓인 시간이 적어요. 눈이 온 달(12~2월)의 TOPIS 파일을 더 넣으면 눈 예측이 좋아져요.")
    print("다음: python train_model.py --car-trips " + os.path.relpath(args.out, HERE))


if __name__ == "__main__":
    main()
