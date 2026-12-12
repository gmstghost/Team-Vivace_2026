#!/usr/bin/env python3
"""
몇 분 일찍? — 서울·경기 버스 전 노선의 정류장 받기 (버스 OpenAPI) → data/routes.json

사용법
  export DATA_GO_KR_KEY='공공데이터포털 인증키'      # 없으면 KMA_KEY를 씁니다 (같은 포털 키)
  python fetch_routes.py                    # 서울·경기 전 노선. 하루 호출 한도에 걸리면 저장하고 멈춤 → 다음 날 다시 실행하면 이어서
  python fetch_routes.py --region seoul     # 서울만 (gyeonggi: 경기만)
  python fetch_routes.py --limit 500        # 이번에는 API를 최대 500번만 부름
  python fetch_routes.py --refresh          # 노선 목록과 정류장을 처음부터 다시 받기
  python fetch_routes.py search 9401        # 이름으로 노선 찾기 (받아 둔 목록에서, 없으면 API로)
  python train_model.py                     # 받은 정류장으로 model.json 다시 만들기

공공데이터포털에서 아래 두 서비스를 '활용 신청'해야 합니다 (인증키는 하나로 같이 씀).
  서울: 서울특별시_노선정보조회 서비스   http://ws.bus.go.kr/api/rest/busRouteInfo/
  경기: 경기도_버스노선 조회 (v2)       https://apis.data.go.kr/6410000/busrouteservice/v2/
  호출 한도(하루 몇 번)는 포털 마이페이지 → 활용 신청 현황에서 확인하세요. 한도보다 노선이 많으면 며칠에 나눠 받습니다.

순서
  1) 노선 목록: 노선 번호 검색을 0~9로 한 번씩(지역마다 10번) 불러 모든 노선을 모읍니다.
     번호에 숫자가 없는 노선은 빠질 수 있습니다. 폐지 노선은 뺍니다.
     경기 목록에 섞여 나오는 서울 노선(districtCd 1)은 서울 API 것을 씁니다.
  2) 정류장: 아직 안 받은 노선마다 경유 정류소 목록을 부릅니다(노선마다 1번). 50개마다 저장합니다.

만드는 것 (data/routes.json)
  routes: {"seoul:100100022": {region, route_id, no, name, type, type_name, from, to, km, dirs}, ...}
    type      칩 색: 간선·지선·광역·순환·마을 (type_name은 API의 원래 이름)
    km        한 방향 평균 길이
    dirs      [{name: '○○ 방면', stops: [[정류장 이름, 첫 정류장부터 km], ...]}]
              회차 지점에서 둘로 나눠 양방향을 모두 넣습니다(회차 지점이 없으면 한 방향).
              거리는 정류장 좌표 사이 직선거리 × 1.3(도로가 돌아가는 만큼)입니다.
  links:  {ROUTES의 id: "seoul:100100022"}   train_model.py ROUTES에 api를 적은 노선(예측표를 따로 학습하는 노선)

두 API 모두 맑은 날 운행 시간은 주지 않습니다. 버스 시간(base)은 train_model.py가 거리 ÷ 평균 속도로 추정합니다.
"""
import argparse
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "routes.json")

SEOUL = "http://ws.bus.go.kr/api/rest/busRouteInfo/"
GG = "https://apis.data.go.kr/6410000/busrouteservice/v2/"
DETOUR = 1.3       # 직선거리 → 도로 거리
SAVE_EVERY = 50    # 정류장을 이만큼 받을 때마다 저장
REGIONS = ("seoul", "gyeonggi")

# 서울 routeType 코드 → (칩 색, 이름). 9 폐지는 받지 않음
SEOUL_TYPES = {
    "1": ("광역", "공항"), "2": ("마을", "마을"), "3": ("간선", "간선"), "4": ("지선", "지선"),
    "5": ("순환", "순환"), "6": ("광역", "광역"), "7": ("지선", "인천"), "8": ("지선", "경기"),
    "0": ("지선", "공용"),
}
# 경기 routeTypeCd → 칩 색 (이름은 API의 routeTypeName을 그대로 씀)
GG_TYPES = {
    "11": "광역", "12": "지선", "13": "지선", "14": "광역", "15": "지선", "16": "순환",
    "21": "광역", "22": "지선", "23": "지선", "30": "마을",
    "41": "광역", "42": "광역", "43": "광역", "51": "광역", "52": "광역", "53": "광역",
}


class ApiError(Exception):
    pass


class QuotaError(ApiError):
    """하루 호출 한도를 넘음 → 저장하고 멈춤"""


class Budget:
    """--limit: 이번 실행에서 API를 부를 수 있는 횟수"""
    def __init__(self, limit):
        self.left = limit if limit and limit > 0 else None
        self.used = 0

    def take(self):
        if self.left is not None:
            if self.left <= 0:
                raise QuotaError("--limit에 정한 호출 수를 다 썼습니다")
            self.left -= 1
        self.used += 1


BUDGET = Budget(None)


# ── 호출 ─────────────────────────────────────────────────
def service_key():
    key = os.environ.get("DATA_GO_KR_KEY") or os.environ.get("KMA_KEY")
    if not key:
        raise SystemExit("인증키가 없습니다. export DATA_GO_KR_KEY='공공데이터포털 인증키' 후 다시 실행하세요.")
    return key.strip()


def get_json(base, op, params):
    """공공데이터포털 키는 '인코딩'(%가 들어 있음)과 '디코딩' 두 가지가 있어서, 이미 인코딩된 키는 그대로 붙임."""
    BUDGET.take()
    key = service_key()
    q = urllib.parse.urlencode(params)
    k = key if "%" in key else urllib.parse.quote(key, safe="")
    url = f"{base}{op}?serviceKey={k}&{q}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "mbi-fetch-routes"})
    with urllib.request.urlopen(req, timeout=30) as res:
        body = res.read().decode("utf-8", "replace")
    try:
        return json.loads(body)
    except ValueError:
        # 인증키 오류·호출 한도 초과는 JSON이 아니라 XML로 옴
        msg = body.strip().replace("\n", " ")[:300]
        if "LIMITED_NUMBER_OF_SERVICE_REQUESTS" in body or "<returnReasonCode>22<" in body:
            raise QuotaError(f"{op}: 오늘 호출 한도를 넘었습니다")
        raise ApiError(f"{op}: JSON이 아닌 응답 — 인증키·활용 신청을 확인하세요. 응답: {msg}")


def as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def seoul(op, **params):
    data = get_json(SEOUL, op, dict(params, resultType="json"))
    head = data.get("msgHeader") or {}
    code = str(head.get("headerCd", ""))
    if code == "4":        # 결과 없음
        return []
    if code != "0":
        msg = str(head.get("headerMsg") or data)
        if "초과" in msg or "LIMITED" in msg:
            raise QuotaError(f"서울 {op}: {msg}")
        raise ApiError(f"서울 {op}: {msg}")
    return as_list((data.get("msgBody") or {}).get("itemList"))


def gyeonggi(op, list_key, **params):
    data = get_json(GG, op, dict(params, format="json"))
    res = data.get("response", data)
    head = res.get("msgHeader") or {}
    code = str(head.get("resultCode", ""))
    if code == "4":
        return []
    if code != "0":
        msg = str(head.get("resultMessage") or res)
        if "초과" in msg or "LIMITED" in msg:
            raise QuotaError(f"경기 {op}: {msg}")
        raise ApiError(f"경기 {op}: {msg}")
    return as_list((res.get("msgBody") or {}).get(list_key))


# ── 노선 목록 ────────────────────────────────────────────
def label(no):
    return no + "번" if no[-1:].isdigit() else no


def search_seoul(keyword):
    out = []
    for it in seoul("getBusRouteList", strSrch=keyword):
        t = str(it.get("routeType"))
        if t not in SEOUL_TYPES:      # 9 폐지 등
            continue
        chip, tname = SEOUL_TYPES[t]
        no = str(it.get("busRouteNm", "")).strip()
        out.append({"region": "seoul", "route_id": str(it.get("busRouteId")), "no": no, "name": label(no),
                    "type": chip, "type_name": tname,
                    "from": it.get("stStationNm") or "", "to": it.get("edStationNm") or ""})
    return out


def search_gyeonggi(keyword):
    out = []
    for it in gyeonggi("getBusRouteListv2", "busRouteList", keyword=keyword):
        if str(it.get("districtCd", "")) == "1":   # 서울 노선은 서울 API 것을 씀
            continue
        no = str(it.get("routeName", "")).strip()
        out.append({"region": "gyeonggi", "route_id": str(it.get("routeId")), "no": no, "name": label(no),
                    "type": GG_TYPES.get(str(it.get("routeTypeCd")), "지선"),
                    "type_name": it.get("routeTypeName") or "",
                    "from": it.get("startStationName") or it.get("stStaNm") or "",
                    "to": it.get("endStationName") or it.get("edStaNm") or "",
                    "area": it.get("regionName") or ""})
    return out


SEARCH = {"seoul": search_seoul, "gyeonggi": search_gyeonggi}
key_of = lambda r: f"{r['region']}:{r['route_id']}"


def fetch_index(region):
    """노선 번호에 0~9를 넣어 검색한 결과를 합쳐 그 지역 전 노선을 만듦."""
    found = {}
    for d in "0123456789":
        for r in SEARCH[region](d):
            found[key_of(r)] = r
    return found


# ── 정류장 ───────────────────────────────────────────────
def km_between(a, b):
    """좌표(경도, 위도) 사이 거리(km) × 도로 보정. 좌표가 없으면 0.4km(서울 평균 정류장 간격)로 둠."""
    if not (a["x"] and a["y"] and b["x"] and b["y"]):
        return 0.4
    lat = math.radians((a["y"] + b["y"]) / 2)
    dx = math.radians(b["x"] - a["x"]) * math.cos(lat)
    dy = math.radians(b["y"] - a["y"])
    return 6371.0 * math.hypot(dx, dy) * DETOUR


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def seoul_stations(route_id):
    rows = seoul("getStaionByRoute", busRouteId=route_id)   # 'Staion'은 API 이름 그대로(오타 아님)
    rows.sort(key=lambda r: int(num(r.get("seq"))))
    return [{"name": str(r.get("stationNm", "")).strip(), "turn": r.get("transYn") == "Y",
             "x": num(r.get("gpsX")), "y": num(r.get("gpsY"))} for r in rows]


def gyeonggi_stations(route_id):
    rows = gyeonggi("getBusRouteStationListv2", "busRouteStationList", routeId=route_id)
    rows.sort(key=lambda r: int(num(r.get("stationSeq"))))
    return [{"name": str(r.get("stationName", "")).strip(), "turn": str(r.get("turnYn", "")).upper() == "Y",
             "x": num(r.get("x")), "y": num(r.get("y"))} for r in rows]


def split_dirs(st):
    """회차 지점에서 둘로 나눔. 회차 정류장은 양쪽에 다 들어감(거기서 내리고, 거기서 탈 수 있음).
    회차 표시가 없거나 맨 앞·맨 뒤면 한 방향."""
    turns = [i for i, s in enumerate(st) if s["turn"]]
    t = turns[0] if turns else -1
    legs = [st[: t + 1], st[t:]] if 0 < t < len(st) - 1 else [st]
    dirs = []
    for leg in legs:
        if len(leg) < 2:
            continue
        pos, stops = 0.0, []
        for i, s in enumerate(leg):
            if i:
                pos += km_between(leg[i - 1], s)
            stops.append([s["name"], round(pos, 2)])
        dirs.append({"name": f"{leg[-1]['name']} 방면", "stops": stops})
    return dirs


def fetch_stops(info):
    st = seoul_stations(info["route_id"]) if info["region"] == "seoul" else gyeonggi_stations(info["route_id"])
    st = [s for s in st if s["name"]]
    if len(st) < 2:
        raise ApiError(f"{info['name']}: 정류장 목록이 비어 있습니다 (routeId {info['route_id']})")
    dirs = split_dirs(st)
    info["dirs"] = dirs
    info["km"] = round(sum(d["stops"][-1][1] for d in dirs) / len(dirs), 2)
    if not info["from"]:
        info["from"] = st[0]["name"]
    if not info["to"]:
        info["to"] = dirs[0]["stops"][-1][0]


# ── ROUTES(따로 학습하는 노선)와 잇기 ─────────────────────
def link(route, routes):
    """ROUTES 한 줄의 api 설정에 맞는 노선을 받아 둔 목록에서 찾음."""
    api = route["api"]
    region = api.get("region", "seoul")
    if api.get("routeId"):
        k = f"{region}:{api['routeId']}"
        if k in routes:
            return k
        raise ApiError(f"{route['id']}: {k} 노선이 목록에 없습니다")
    name = str(api.get("name") or route["id"])
    hits = [k for k, r in routes.items() if r["region"] == region and r["no"] == name]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise ApiError(f"{route['id']}: {region}에 '{name}' 노선이 없습니다. python fetch_routes.py search {name}")
    lines = "\n".join(f"      routeId {routes[k]['route_id']}  {routes[k]['type_name']}  {routes[k]['from']} → {routes[k]['to']}"
                      for k in hits)
    raise ApiError(f"{route['id']}: '{name}' 노선이 {len(hits)}개입니다. ROUTES의 api에 routeId를 적으세요\n{lines}")


# ── 저장 ─────────────────────────────────────────────────
def load():
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data.get("routes"), dict) and all(":" in k for k in data["routes"]):
            return data
        print("  data/routes.json이 옛 형식이라 새로 받습니다")
    return {"routes": {}, "links": {}, "index_at": {}}


def save(data):
    data["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUT)


# ── 실행 ─────────────────────────────────────────────────
def cmd_search(name):
    data = load()
    hits = [r for r in data["routes"].values() if name in r["no"]]
    errors = []
    if not hits:
        for reg in REGIONS:
            try:
                hits += [r for r in SEARCH[reg](name)]
            except (ApiError, OSError) as e:
                errors.append(f"{reg}: {e}")
    for e in errors:
        print("  ! " + e)
    if not hits:
        print(f"'{name}' 노선이 없습니다.")
        return
    print(f"'{name}' 검색 결과 {len(hits)}개 — ROUTES의 api에 region과 routeId를 적으세요")
    for h in sorted(hits, key=lambda r: (r["region"], r["no"]))[:60]:
        area = f" ({h['area']})" if h.get("area") else ""
        ends = f"  {h['from']} → {h['to']}" if h["from"] or h["to"] else ""
        got = "  [정류장 아직 안 받음]" if key_of(h) in data["routes"] and not h.get("dirs") else ""
        print(f"  {h['region']:<9} routeId {h['route_id']:<12} {h['name']:<8} {h['type_name']}{area}{ends}{got}")


def cmd_fetch(regions, refresh, delay):
    data = load()
    routes = data["routes"]
    if refresh:
        routes.clear()
        data["index_at"] = {}
    stopped = None

    # 1) 노선 목록 (지역마다 한 번 받아 두면 --refresh 전까지 다시 안 받음)
    for reg in regions:
        if data["index_at"].get(reg):
            continue
        try:
            idx = fetch_index(reg)
        except QuotaError as e:
            stopped = str(e)
            break
        except (ApiError, OSError) as e:
            print(f"  ! {reg} 노선 목록을 받지 못했습니다: {e}")
            continue
        for k, r in idx.items():
            if k in routes:   # 받아 둔 정류장은 살림
                r.update({x: routes[k][x] for x in ("dirs", "km") if x in routes[k]})
            routes[k] = r
        data["index_at"][reg] = datetime.now().strftime("%Y-%m-%d %H:%M")
        print(f"  {reg} 노선 목록: {len(idx):,}개")
        save(data)

    # 2) 정류장 (아직 안 받은 노선만)
    todo = [k for k, r in routes.items() if r["region"] in regions and not r.get("dirs") and not r.get("failed")]
    got, failed = 0, []
    if todo and not stopped:
        print(f"  정류장을 받을 노선 {len(todo):,}개")
    for n, k in enumerate(todo if not stopped else []):
        try:
            fetch_stops(routes[k])
            got += 1
        except QuotaError as e:
            stopped = str(e)
            break
        except (ApiError, OSError) as e:
            failed.append(k)
            routes[k]["failed"] = str(e)[:200]
        if (n + 1) % SAVE_EVERY == 0:
            save(data)
            print(f"    {n + 1:,}/{len(todo):,}")
        if delay:
            time.sleep(delay)

    # 3) ROUTES와 잇기
    try:
        from train_model import ROUTES
    except ImportError:
        ROUTES = []
    data["links"] = {}
    for r in ROUTES:
        if not r.get("api"):
            continue
        try:
            k = link(r, routes)
            data["links"][r["id"]] = k
            if not routes[k].get("dirs"):
                print(f"  ! {r['id']}: 아직 정류장을 못 받았습니다 ({k})")
        except ApiError as e:
            print(f"  ! {e}")
    save(data)

    done = sum(1 for r in routes.values() if r.get("dirs"))
    left = sum(1 for r in routes.values() if not r.get("dirs") and not r.get("failed"))
    print(f"\n저장: {OUT}")
    print(f"  정류장 받은 노선 {done:,}개 (이번에 {got:,}개, API {BUDGET.used:,}번 호출), 남은 노선 {left:,}개, 실패 {len(failed):,}개")
    if failed:
        print("  실패한 노선은 --refresh 하거나 data/routes.json에서 그 노선의 failed를 지우면 다시 받습니다")
    if stopped:
        print(f"  멈춤: {stopped}. 같은 명령을 다시 실행하면 이어서 받습니다")
    print("다음: python train_model.py  → model.json에 정류장이 들어갑니다")
    if stopped and left:
        sys.exit(2)


def main():
    ap = argparse.ArgumentParser(description="서울·경기 버스 전 노선의 정류장 받기")
    ap.add_argument("command", nargs="?", default="fetch", help="fetch(기본) 또는 search")
    ap.add_argument("name", nargs="?", help="search할 노선 이름 (예: 9401)")
    ap.add_argument("--region", choices=REGIONS, help="한 지역만")
    ap.add_argument("--limit", type=int, help="이번 실행에서 API를 부를 최대 횟수")
    ap.add_argument("--refresh", action="store_true", help="노선 목록과 정류장을 처음부터 다시")
    ap.add_argument("--delay", type=float, default=0.05, help="호출 사이 쉬는 초 (기본 0.05)")
    a = ap.parse_args()
    global BUDGET
    BUDGET = Budget(a.limit)
    if a.command == "search":
        if not a.name:
            raise SystemExit("python fetch_routes.py search 노선이름")
        cmd_search(a.name)
    elif a.command == "fetch":
        cmd_fetch([a.region] if a.region else list(REGIONS), a.refresh, a.delay)
    else:
        raise SystemExit("명령은 fetch 또는 search입니다")


if __name__ == "__main__":
    main()
