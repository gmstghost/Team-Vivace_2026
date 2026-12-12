# -*- coding: utf-8 -*-
"""
리트립 로컬 서버 (설치할 것 없음, 파이썬 기본 기능만 사용)

하는 일
  1) 이 폴더의 웹사이트(index.html, route.html)를 http://localhost:8000 으로 열어 줌
  2) 공공데이터포털 기상청 API를 대신 불러 줌
     - 브라우저에서 공공데이터포털 API를 바로 부르면 CORS 때문에 막혀서, 서버가 중간에서 받아 전달함
     - 인증키가 웹페이지 코드에 드러나지 않음

실행
  1) 공공데이터포털(data.go.kr)에서 '기상청_단기예보 통보문 조회서비스' 활용신청 (자동승인, 무료)
  2) 마이페이지에서 받은 '일반 인증키'를 이 폴더의 api_key.txt 파일에 붙여넣기
  3) 터미널에서:  python server.py
  4) 브라우저에서: http://localhost:8000  (길찾기: http://localhost:8000/route.html)

인증키가 없어도 웹사이트와 실시간 날씨(Open-Meteo)는 그대로 작동하고, 기상청 특보 문구만 빠짐.
"""
import http.server
import json
import os
import socketserver
import urllib.parse
import urllib.request

PORT = 8000
HERE = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = os.path.join(HERE, "api_key.txt")
STN_ID = "143"  # 발표관서: 143 = 대구지방기상청(대구·경북). 108 = 기상청(전국)

KMA_SITUATION_URL = "https://apis.data.go.kr/1360000/VilageFcstMsgService/getWthrSituation"


def load_key():
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not key and os.path.exists(KEY_FILE):
        with open(KEY_FILE, encoding="utf-8") as f:
            key = f.read().strip()
    return key


def call_kma_situation(key):
    """기상청 단기예보 통보문: wn(특보), wr(예비특보), wfSv1(기상 개황)"""
    # 인증키는 Encoding(%가 들어 있음) / Decoding 어느 쪽을 넣어도 되게 처리
    k = key if "%" in key else urllib.parse.quote(key, safe="")
    q = urllib.parse.urlencode({"pageNo": "1", "numOfRows": "10", "dataType": "JSON", "stnId": STN_ID})
    url = f"{KMA_SITUATION_URL}?serviceKey={k}&{q}"
    with urllib.request.urlopen(url, timeout=8) as r:
        raw = r.read().decode("utf-8", errors="replace")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # 인증키 오류 등은 XML로 올 때가 있음
        return {"ok": False, "error": "기상청 응답이 JSON이 아님(인증키나 활용신청 확인): " + raw[:200]}
    header = data.get("response", {}).get("header", {})
    if header.get("resultCode") not in (None, "00"):
        return {"ok": False, "error": f"{header.get('resultCode')} {header.get('resultMsg')}"}
    items = data.get("response", {}).get("body", {}).get("items", {}).get("item", [])
    if isinstance(items, dict):
        items = [items]
    it = items[0] if items else {}
    return {"ok": True, "stnId": STN_ID, "tmFc": it.get("tmFc"), "wn": it.get("wn"),
            "wr": it.get("wr"), "overview": it.get("wfSv1")}


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=HERE, **kwargs)

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/kma/warning":
            key = load_key()
            if not key:
                return self.send_json({"ok": False, "error": "api_key.txt에 공공데이터포털 인증키를 넣어 주세요"})
            try:
                return self.send_json(call_kma_situation(key))
            except Exception as e:  # 네트워크 오류 등
                return self.send_json({"ok": False, "error": str(e)})
        return super().do_GET()


if __name__ == "__main__":
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("", PORT), Handler) as httpd:
        print(f"리트립 서버 실행 중 → http://localhost:{PORT}  (길찾기: http://localhost:{PORT}/route.html)")
        print("인증키:", "있음" if load_key() else "없음 (기상청 특보 문구 없이 실행)")
        print("끄려면 Ctrl + C")
        httpd.serve_forever()
