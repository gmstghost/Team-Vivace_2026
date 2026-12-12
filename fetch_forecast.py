#!/usr/bin/env python3
"""
몇 분 일찍? — 기상청 단기예보를 받아 data/forecast.json으로 바꾸기

사용법
  export KMA_KEY='공공데이터포털 인증키(Decoding 키)'
  python fetch_forecast.py                       # 가장 최근 발표분(밤에는 20시 발표분)
  python fetch_forecast.py --snow-now 3.5        # 지금 쌓인 눈을 직접 넣기 (ASOS가 안 될 때)
  python fetch_forecast.py --scenario snow       # API 없이 시연용 시나리오를 forecast.json으로 복사

웹앱은 기상청을 직접 부르지 않고 이 스크립트가 만든 파일만 읽습니다.
(브라우저에서 부르면 인증키가 그대로 보이고, 공공 API는 브라우저 호출을 막는 경우가 많기 때문)

모델 입력으로 바꾸는 규칙
  시간당 비(precip) = 그 시간의 PCP
  기온(temp)        = 그 시간의 TMP
  쌓인 눈(snow)     = 지금 관측된 적설 + 지금부터 그 시간까지 SNO(1시간 신적설)의 합
                      → 모델은 '쌓여 있는 눈'으로 배웠으므로 SNO를 그대로 넣으면 안 됩니다.
"""
import argparse
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))

VILAGE_URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"
ASOS_URL = "https://apis.data.go.kr/1360000/AsosHourlyInfoService/getWthrDataList"
BASE_TIMES = [2, 5, 8, 11, 14, 17, 20, 23]   # 하루 8번 발표
HOURS = range(4, 12)                         # 웹앱이 쓰는 내일 아침 시간대 (4시~11시)


def to_number(text):
    """'강수없음' → 0, '1mm 미만' → 0.5, '30.0~50.0mm' → 40, '50.0mm 이상' → 50, '6.0mm' → 6"""
    if text is None:
        return 0.0
    s = str(text).strip()
    if s in ("", "-", "-999", "-998.9") or "없음" in s:
        return 0.0
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
    if not nums:
        return 0.0
    if "~" in s and len(nums) >= 2:
        return (nums[0] + nums[1]) / 2
    if "미만" in s:
        return nums[0] / 2
    return nums[0]   # '이상'과 일반 숫자는 그 값


def latest_base(now):
    """발표 뒤 10분은 지나야 자료가 올라오므로 여유를 둠"""
    t = now - timedelta(minutes=15)
    for h in reversed(BASE_TIMES):
        if t.hour >= h:
            return t.replace(hour=h, minute=0, second=0, microsecond=0)
    prev = t - timedelta(days=1)
    return prev.replace(hour=23, minute=0, second=0, microsecond=0)


class ApiHttpError(RuntimeError):
    def __init__(self, code, body):
        self.code = code
        super().__init__(f"HTTP {code}: {body}")


HTTP_HINTS = {
    401: "인증키가 틀렸거나 등록되지 않았어요. 포털 마이페이지의 '일반 인증키'를 그대로 넣었는지 확인하세요.",
    403: "이 인증키로 이 서비스를 쓸 권한이 없어요. 포털에서 '기상청_단기예보 ((구)_동네예보) 조회서비스'"
         "(ASOS는 '기상청_지상(종관, ASOS) 시간자료 조회서비스')를 활용 신청했는지, 승인됐는지 확인하세요. "
         "서비스마다 따로 신청해야 하고, 승인 직후 1~2시간은 403이 날 수 있어요.",
    429: "호출이 너무 많아요. 잠시 뒤 다시 하거나 하루 호출 한도를 확인하세요.",
}


def encode_key(key):
    """포털 키는 '인코딩'(%가 들어 있음)과 '디코딩' 두 가지. 인코딩 키를 또 인코딩하면 %가 %25로 바뀌어 키가 망가짐.
    디코딩 키는 +, / 같은 글자가 있어 urlencode가 그대로 두면 깨지므로 직접 인코딩."""
    key = key.strip()
    return key if "%" in key else urllib.parse.quote(key, safe="")


def call(url, params):
    key = params.pop("serviceKey")
    q = "serviceKey=" + encode_key(key) + "&" + urllib.parse.urlencode(params)
    # Python 기본 User-Agent(Python-urllib)를 막는 서버가 있어 이름을 붙임
    # 해외 서버(GitHub Actions)에서는 apis.data.go.kr 연결이 자주 시간 초과됨.
    # 오래 기다리고, 끊기면 잠깐 쉬었다 다시, https가 계속 안 되면 http로도 시도 (포털이 둘 다 받음)
    tries = [url, url, url.replace("https://", "http://", 1), url.replace("https://", "http://", 1)]
    raw = None
    for n, u in enumerate(tries, 1):
        req = urllib.request.Request(u + "?" + q, headers={"User-Agent": "mbi-fetch-forecast", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                raw = r.read().decode("utf-8")
            break
        except urllib.error.HTTPError as e:
            # 서버가 보낸 이유를 보여 줌 (주소에는 인증키가 들어 있어서 출력하지 않음)
            body = e.read().decode("utf-8", "replace").strip().replace("\n", " ")[:300]
            raise ApiHttpError(e.code, body or e.reason) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            print(f"  연결 실패 {n}/{len(tries)} ({u.split('://')[0]}): {getattr(e, 'reason', e)}", file=sys.stderr)
            if n == len(tries):
                raise
            time.sleep(5 * n)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # 키가 막 발급됐거나 틀리면 XML 오류가 옵니다 (발급 직후 1~2시간은 안 될 수 있음)
        raise RuntimeError("JSON이 아닌 응답: " + raw[:200])
    header = data.get("response", {}).get("header", {})
    if header.get("resultCode") not in ("00", None):
        raise RuntimeError(f"API 오류 {header.get('resultCode')}: {header.get('resultMsg')}")
    items = data["response"]["body"]["items"]
    return items.get("item", []) if isinstance(items, dict) else []


def fetch_vilage(key, base, nx, ny, rows=1000, max_pages=5):
    """발표분에 따라 며칠 뒤까지 들어 있어 1000개를 넘기도 하므로, 꽉 찬 쪽이 오면 다음 쪽도 받음"""
    items = []
    for page in range(1, max_pages + 1):
        try:
            got = call(VILAGE_URL, {
                "serviceKey": key, "pageNo": page, "numOfRows": rows, "dataType": "JSON",
                "base_date": base.strftime("%Y%m%d"), "base_time": base.strftime("%H00"), "nx": nx, "ny": ny,
            })
        except RuntimeError as e:
            if page > 1 and "API 오류 03" in str(e):   # 03 = 자료 없음: 앞쪽에서 딱 맞게 끝났음
                break
            raise
        items += got
        if len(got) < rows:
            break
    return items


def fetch_snow_now(key, now, stn="108"):
    """ASOS 시간자료에서 서울(108)의 가장 최근 적설(dsnw, cm).
    이 서비스는 전날까지만 주는 경우가 있어 오늘 → 어제 순서로 찾아봅니다.
    오늘 낮에 내린 눈이 빠질 수 있으니, 눈 오는 날에는 --snow-now로 확인한 값을 넣으세요."""
    for d in (now, now - timedelta(days=1)):
        end_hh = now.hour - 1 if d.date() == now.date() else 23
        if end_hh < 0:
            continue
        try:
            items = call(ASOS_URL, {
                "serviceKey": key, "pageNo": 1, "numOfRows": 24, "dataType": "JSON",
                "dataCd": "ASOS", "dateCd": "HR", "stnIds": stn,
                "startDt": d.strftime("%Y%m%d"), "startHh": "00",
                "endDt": d.strftime("%Y%m%d"), "endHh": f"{end_hh:02d}",
            })
        except Exception as e:  # 자료가 아직 없으면 오류가 오기도 함
            print(f"  ASOS {d:%m-%d}: {e}", file=sys.stderr)
            continue
        for it in reversed(items):
            if str(it.get("dsnw", "")).strip() not in ("", "None"):
                return to_number(it["dsnw"]), it.get("tm")
        if items:
            return 0.0, items[-1].get("tm")   # 적설 칸이 비어 있으면 쌓인 눈 없음
    return None, None


def build(items, base, snow_now, place, now):
    # 웹앱과 같은 규칙: 받는 시각이 새벽 4시 전이면 오늘 아침, 그 뒤면 내일 아침
    # (발표 시각으로 정하면 05시 발표분을 아침에 받을 때 이미 지난 오늘 아침이 됨. 단기예보는 모레까지 있어 내일 아침도 들어 있음)
    for_date = now.date() if now.hour < 4 else now.date() + timedelta(days=1)
    by_time = {}
    for it in items:
        t = datetime.strptime(it["fcstDate"] + it["fcstTime"], "%Y%m%d%H%M").replace(tzinfo=KST)
        by_time.setdefault(t, {})[it["category"]] = it["fcstValue"]

    hours = {}
    for h in HOURS:
        target = datetime.combine(for_date, datetime.min.time()).replace(hour=h, tzinfo=KST)
        cur = by_time.get(target)
        if not cur:
            continue
        # 지금부터 그 시간까지 새로 내릴 눈을 더함 (녹는 양은 빼지 않음 = 안 늦는 쪽)
        new_snow = sum(to_number(v.get("SNO")) for t, v in by_time.items() if now < t <= target)
        hours[str(h)] = {
            "precip": round(to_number(cur.get("PCP")), 1),
            "snow": round(snow_now + new_snow, 1),
            "temp": round(float(cur.get("TMP", 0)), 1),
            "pop": int(float(cur.get("POP", 0))),
        }
    return {
        "issued": base.strftime("%Y-%m-%d %H:%M"),
        "for_date": for_date.isoformat(),
        "place": place,
        "snow_now": round(snow_now, 1),
        "hours": hours,
    }


def main():
    ap = argparse.ArgumentParser(description="기상청 단기예보 → data/forecast.json")
    ap.add_argument("--key", default=os.environ.get("KMA_KEY"), help="공공데이터포털 인증키 (또는 KMA_KEY 환경변수)")
    ap.add_argument("--nx", type=int, default=60)
    ap.add_argument("--ny", type=int, default=127)
    ap.add_argument("--place", default="서울 종로구 (60, 127)")
    ap.add_argument("--snow-now", type=float, help="지금 쌓인 눈(cm)을 직접 지정")
    ap.add_argument("--scenario", help="API 대신 data/scenarios/<이름>.json을 복사 (snow, clear, rain)")
    ap.add_argument("--out", default=os.path.join(HERE, "data", "forecast.json"))
    args = ap.parse_args()

    if args.scenario:
        src = os.path.join(HERE, "data", "scenarios", args.scenario + ".json")
        shutil.copyfile(src, args.out)
        print(f"시나리오 {src} → {args.out}")
        return

    if not args.key:
        sys.exit("인증키가 없습니다. --key 또는 KMA_KEY 환경변수로 넣거나, --scenario snow 로 시연하세요.")

    now = datetime.now(KST)
    base = latest_base(now)
    print(f"단기예보 {base:%Y-%m-%d %H:%M} 발표분, 격자 ({args.nx}, {args.ny})")
    try:
        items = fetch_vilage(args.key, base, args.nx, args.ny)
    except ApiHttpError as e:
        key = args.key.strip()
        print(f"단기예보를 받지 못했어요 — {e}", file=sys.stderr)
        print(f"  인증키: {len(key)}자, {'인코딩 키(%가 들어 있음)' if '%' in key else '디코딩 키'}", file=sys.stderr)
        sys.exit("  " + HTTP_HINTS.get(e.code, "공공데이터포털 서비스 상태와 인증키를 확인하세요."))
    except (RuntimeError, OSError) as e:
        sys.exit(f"단기예보를 받지 못했어요 — {e}")
    print(f"  예보 항목 {len(items)}개")

    if args.snow_now is not None:
        snow_now, src = args.snow_now, "직접 입력"
    else:
        snow_now, tm = fetch_snow_now(args.key, now)
        src = f"ASOS 108 {tm}" if tm else "ASOS 실패 → 0으로 둠"
        snow_now = snow_now or 0.0
    print(f"  지금 쌓인 눈 {snow_now}cm ({src})")

    fc = build(items, base, snow_now, args.place, now)
    if not fc["hours"]:
        sys.exit("내일 아침 예보 시간이 비어 있습니다. 발표 시각과 격자 번호를 확인하세요.")
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(fc, f, ensure_ascii=False, indent=2)
    print(f"저장: {args.out}")
    for h, v in fc["hours"].items():
        print(f"  {h:>2}시  비 {v['precip']:>4}mm  쌓인 눈 {v['snow']:>4}cm  기온 {v['temp']:>5}°C  강수확률 {v['pop']}%")


if __name__ == "__main__":
    main()
