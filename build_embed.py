#!/usr/bin/env python3
"""
몇 분 일찍? — 인터넷·서버 없이 여는 한 장짜리 파일 만들기 (--embed 백업)

  python build_embed.py            → dist/몇분일찍-오프라인.html

CSS, JS, data/*.json, 아이콘을 index.html 하나에 넣습니다.
USB에 담아 두면 더블클릭(file://)으로도 열립니다. (설치·오프라인 캐시는 안 됨)
"""
import base64
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))


def read(*p):
    with open(os.path.join(HERE, *p), encoding="utf-8") as f:
        return f.read()


def load_json(*p):
    path = os.path.join(HERE, *p)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    html = read("index.html")
    css = read("css", "app.css")
    model_js = read("js", "model.js")
    app_js = read("js", "app.js")

    scenarios = {}
    sc_dir = os.path.join(HERE, "data", "scenarios")
    for name in sorted(os.listdir(sc_dir)):
        if name.endswith(".json"):
            scenarios[name[:-5]] = load_json("data", "scenarios", name)
    embed = {
        "model": load_json("data", "model.json"),
        "backtest": load_json("data", "backtest.json"),
        "forecast": load_json("data", "forecast.json"),
        "scenarios": scenarios,
    }
    if not embed["model"]:
        raise SystemExit("data/model.json이 없습니다. 먼저 python train_model.py를 실행하세요.")
    data_js = "window.MBI_EMBED = " + json.dumps(embed, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/") + ";"

    with open(os.path.join(HERE, "icons", "icon-192.png"), "rb") as f:
        icon = "data:image/png;base64," + base64.b64encode(f.read()).decode()

    html = re.sub(r'\s*<link rel="manifest"[^>]*>', "", html)
    html = html.replace('<link rel="stylesheet" href="css/app.css">', "<style>\n" + css + "\n</style>")
    html = html.replace('<script src="js/model.js"></script>',
                        "<script>\n" + data_js + "\n</script>\n  <script>\n" + model_js + "\n</script>")
    html = html.replace('<script src="js/app.js"></script>', "<script>\n" + app_js + "\n</script>")
    html = html.replace("icons/icon-192.png", icon)

    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    out = os.path.join(HERE, "dist", "몇분일찍-오프라인.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"저장: {out} ({os.path.getsize(out) / 1024:.0f}KB)")


if __name__ == "__main__":
    main()
