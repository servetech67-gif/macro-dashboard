"""FRED가 최근 10년만 주는 S&P 500과 다우의 앞부분을 Yahoo Finance 일별 종가로 한 번만 채운다.
매일 갱신(update.py)에서는 부르지 않는다. Yahoo 약관은 허락 없는 자동 수집과 재배포를 금지하므로 이 값은 웹에 올리지 않는다."""
import json
import sys
import urllib.request
from datetime import datetime, timedelta

import update as u

for series, symbol in {"SP500": "^GSPC", "DJIA": "^DJI"}.items():
    meta = json.loads((u.DATA / "meta.json").read_text(encoding="utf-8"))
    rows = u.load_rows(series)
    if series in meta["yahoo"]:
        print(series, "이미 채움")
        continue
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/%5E{symbol[1:]}?period1=0&period2=4102444800&interval=1d"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as res:
        r = json.load(res)["chart"]["result"][0]
    early = {(datetime(1970, 1, 1) + timedelta(seconds=t + r["meta"]["gmtoffset"])).date(): round(c, 2)
             for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if c}
    both = [(early[d], v) for d, v in rows if d in early]
    off = sum(abs(a / b - 1) > 1e-4 for a, b in both)
    if len(both) < 1000 or off > len(both) * .005:  # 겹치는 구간이 맞지 않으면 잇지 않는다
        sys.exit(f"{series}: 겹치는 {len(both)}일 중 {off}일 불일치, 중단")
    head = sorted((d, v) for d, v in early.items() if d < rows[0][0])
    u.save_rows(series, head + rows)
    meta["yahoo"][series] = rows[0][0].isoformat()
    u.write("data/meta.json", json.dumps(meta, indent=0, sort_keys=True) + "\n")
    print(series, head[0][0], "~", head[-1][0], len(head), "개 추가, 겹침", len(both), "불일치", off)
