"""중국 자료: 국가통계국, 재정부 국채 수익률 곡선, BIS(LPR 1년), IMF(외환보유액). 표준 라이브러리만 사용.

python china.py    저장하지 않고 모두 받아 보고 최신값만 보인다 (GitHub 서버에서 접속되는지 시험할 때 쓴다)
각 함수는 fetch(시작일 또는 None) -> [(date, value)]. 실패하면 RuntimeError를 낸다.
"""
import csv
import io
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (compatible; macro-dashboard)"}
_down, _lock = {}, {k: threading.RLock() for k in ("통계국", "재정부", "BIS", "IMF")}  # 기관마다 한 번에 하나씩만 요청한다


def _open(who, url, body=None, tries=3, timeout=40):
    """끊긴 기관은 이번 실행에서 다시 부르지 않는다."""
    if who in _down:
        raise RuntimeError(_down[who])
    head = UA | ({"Content-Type": "application/json"} if body else {})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=head, data=body), timeout=timeout) as res:
                return res.read()
        except OSError as e:
            code = getattr(e, "code", None)
            err = f"HTTP {code}" if code else type(e).__name__
            if code and code < 500 and code != 429:  # 거절은 되풀이하지 않는다
                break
        if attempt < tries - 1:
            time.sleep(3 * 2 ** attempt)
    _down[who] = f"{who} 수신 실패 ({err})"
    raise RuntimeError(_down[who])


# ---------- 국가통계국 ----------
NBS = "https://data.stats.gov.cn/dg/website/publicrelease/en/web/external/"
_tree = {}


def _nbs(path, body=None):
    time.sleep(.25)
    raw = _open("통계국", NBS + path, json.dumps(body).encode() if body else None)
    try:
        out = json.loads(raw)
        if not out.get("success"):
            raise ValueError
        return out["data"]
    except (ValueError, AttributeError):
        raise RuntimeError("통계국 응답을 읽지 못했습니다") from None


def _kids(code, pid=""):
    if (code, pid) not in _tree:
        _tree[code, pid] = _nbs(f"new/queryIndexTreeAsync?pid={pid}&code={code}") or []
    return _tree[code, pid]


def _pick(rows, pattern, field="name"):
    found = [r for r in rows if re.search(pattern, " ".join((r.get(field) or "").split()), re.I)]
    if not found:
        raise RuntimeError(f"통계국 표가 바뀌었습니다: {pattern}")
    return found


def nbs(code, category, table, indicator, start, das=None):
    """표를 이름으로 찾아 [(기간, [값])]을 받는다. 기준 개편으로 나뉜 표는 이어 붙인다. code: 1 월, 2 분기, 7 도시별 월"""
    with _lock["통계국"]:
        (root,), out = _kids(code), {}
        rows = _pick(_kids(code, root["_id"]), category)[:1]
        for step in table:
            rows = [r for p in rows for r in _pick(_kids(code, p["_id"]), step)]
        for t in rows:
            if start and t["edate"] and int(t["edate"][:4]) < start.year:
                continue
            ind = _pick(_nbs(f"new/queryIndicatorsByCid?cid={t['_id']}&dt=&name=")["list"], indicator, "i_showname")[0]
            unit = "SS" if code == 2 else "MM"
            a = start or date(1990, 1, 1)
            now = datetime.now(CST)
            span = [f"{a.year}{(a.month + 2) // 3 if code == 2 else a.month:02d}{unit}-{now.year}{4 if code == 2 else 12:02d}{unit}"]
            got = _nbs("stream/esData", {"cid": t["_id"], "indicatorIds": [ind["_id"]], "daCatalogId": "", "das": das or [{"text": "全国", "value": "000000000000"}],
                                         "showType": "3" if das else "1", "dts": span, "rootId": root["_id"]})
            for row in got:
                y, n = int(row["code"][:4]), int(row["code"][4:6])
                vals = [float(v["value"]) for v in row["values"] if v.get("value") not in (None, "")]
                if vals:  # 1~2월처럼 발표하지 않은 달은 값이 비어 있다. 만들지 않는다
                    out[date(y, n * 3 - 2 if code == 2 else n, 1)] = vals
        return sorted(out.items())


def stat(category, table, indicator, code=1, k=1, base=0):
    """base=100이면 '지난해 같은 달=100' 지수를 증감률로 바꾼다."""
    def get(start):
        return [(t, round((v[0] - base) * k, 6)) for t, v in nbs(code, category, table, indicator, start)]
    return get


CITIES = 70


def house(start):
    """70개 도시 신축 상품주택 가격의 전년비를 단순 평균한다. 70개 도시 값이 모두 있는 달만 쓴다."""
    with _lock["통계국"]:
        cid = _pick(_kids(7, _pick(_kids(7, _kids(7)[0]["_id"]), "Price Index")[0]["_id"]), "70 Large and Medium")[0]["_id"]
        areas = [c for top in _nbs(f"getDaCatalogTreeByIndicatorCid?indicatorCid={cid}") for c in top.get("children") or [top]]
        das = max((_nbs(f"getDasByDaCatalogId?daCid={a['_id']}") for a in areas), key=len, default=[])
    if len(das) < CITIES:  # 70개 밖의 라싸가 값 없이 함께 온다
        raise RuntimeError(f"통계국 도시 목록이 {len(das)}개입니다")
    got = nbs(7, "Price Index", ["70 Large and Medium"], "Newly Built Commercial Residential.*same month last year", start,
              [{"text": d["show_name"], "value": d["name_value"]} for d in das])
    return [(t, round(sum(v) / CITIES - 100, 6)) for t, v in got if len(v) == CITIES]


# ---------- 재정부 국채 수익률 곡선 ----------
MOF = "https://yield.chinabond.com.cn/cbweb-czb-web/czb/"
MOF_PAGE = MOF + "moreInfo?locale=en_US&nameType=1"
_curve = {}


def curve(start, tenor):
    """2년과 10년을 함께 받는다. 한 번에 1년까지만 조회된다."""
    with _lock["재정부"]:
        a, today = start or date(2006, 3, 1), datetime.now(CST).date()
        if a not in _curve:
            out, first = {"2Yr": {}, "10Yr": {}}, a
            while a <= today:
                b = min(date(a.year, 12, 31), today)
                raw = _open("재정부", MOF + f"czbQueryYz?zblx=yz&gjqx=2,10&startTime={a}&endTime={b}&locale=en_US&qxmc=1", b"")
                try:
                    for line in json.loads(raw):
                        if line["ycDefName"] in out:
                            out[line["ycDefName"]] |= {datetime.fromtimestamp(t / 1000, CST).date(): float(v) for t, v in line["seriesData"] if v is not None}
                except (ValueError, KeyError, TypeError):
                    raise RuntimeError("재정부 응답을 읽지 못했습니다") from None
                a = date(a.year + 1, 1, 1)
                time.sleep(.4)
            _curve[first] = out
        return sorted(_curve[start or date(2006, 3, 1)][tenor].items())


# ---------- BIS, IMF ----------
_policy = {}


def policy(area, first, start):
    """BIS 정책금리(일별). API가 안 되면 일괄 파일을 한 번만 받아 나라들이 나눠 쓴다. 값이 없는 날(정책금리가 없던 기간)은 뺀다."""
    since = max(start or first, first)
    with _lock["BIS"]:
        if area not in _policy:
            try:
                raw = _open("BIS API", f"https://stats.bis.org/api/v1/data/WS_CBPOL/D.{area}?startPeriod={since}&format=csv", tries=1)
                rows = [(r["TIME_PERIOD"], r["OBS_VALUE"]) for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))]
            except (RuntimeError, KeyError):
                z = zipfile.ZipFile(io.BytesIO(_open("BIS", "https://data.bis.org/static/bulk/WS_CBPOL_csv_flat.zip", timeout=90)))
                for r in csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8-sig")):
                    r = {k.split(":")[0]: v for k, v in r.items() if k}
                    if r["FREQ"].startswith("D"):
                        _policy.setdefault(r["REF_AREA"][:2], []).append((r["TIME_PERIOD"], r["OBS_VALUE"]))
                rows = _policy.get(area, [])
        else:
            rows = _policy[area]
    return sorted((date.fromisoformat(t), float(v)) for t, v in rows if v not in ("", "NaN") and t >= since.isoformat())


def reserves(start):
    """IMF 국제준비자산(IRFCL): 금을 뺀 외화준비자산, 달러 -> 억 달러"""
    url = "https://api.imf.org/external/sdmx/2.1/data/IMF.STA,IRFCL/CHN.IRFCLDT1_IRFCL32_USD.S1XS1311.M" + (f"?startPeriod={start:%Y-%m}" if start else "")
    with _lock["IMF"]:
        raw = _open("IMF", url).decode("utf-8")
    out = {}
    for tag in re.findall(r"<[^>]*\bTIME_PERIOD=[^>]*>", raw):
        t, v = re.search(r'TIME_PERIOD="(\d{4})-M(\d\d)"', tag), re.search(r'OBS_VALUE="([^"]+)"', tag)
        if t and v:
            out[date(int(t[1]), int(t[2]), 1)] = float(v[1]) / 1e8
    return sorted(out.items())


# ---------- 시리즈: 이름 -> (출처, 받는 함수, 원 자료 페이지, 자료 설명) ----------
_page = "https://data.stats.gov.cn/dg/website/page.html#/pc/national/en/"
_cpi = ["^Consumer Price Indices by Category \\(The same month last year=100\\)$", "^Consumer Price Indices by Category \\(The same month last year=100\\) \\("]
_pmi, _trade, _fin = "Purchasing Managers", "International Trade", "^Finance$"
_gap = ". 1~2월은 합쳐 발표해 빈 달이 있다"


def _s(note, *args, page="monthData", **kw):
    return "중국 국가통계국", stat(*args, **kw), _page + page, note


SERIES = {
    "CN2Y": ("중국 재정부", lambda s: curve(s, "2Yr"), MOF_PAGE, "재정부-중국국채수익률곡선, 2년"),
    "CN10Y": ("중국 재정부", lambda s: curve(s, "10Yr"), MOF_PAGE, "재정부-중국국채수익률곡선, 10년"),
    "CNLPR1Y": ("BIS", lambda s: policy("CN", date(2019, 8, 20), s), "https://data.bis.org/topics/CBPOL", "정책금리 WS_CBPOL D.CN (2019-08-20부터 LPR 1년)"),
    "CNCPI": _s("전국 소비자물가, 지난해 같은 달=100", "Price Index", _cpi, "^Consumer Price Index \\(", base=100),
    "CNCPICORE": _s("식품·에너지 제외 소비자물가, 지난해 같은 달=100", "Price Index", [_cpi[0], _cpi[1] + "(2021|2026|20[3-9]\\d)"], "Excluding Food and Energy", base=100),
    "CNPPI": _s("공업제품 출고가격, 지난해 같은 달=100", "Price Index", ["^Producer Price Indices for Industrial Products by Category$", "^Producer Price Index for Industrial Products \\(The same month last year"], "^Producer Price Index for Industrial Products \\(", base=100),
    "CNGDP": _s("국내총생산 지수(불변가격, 당 분기), 지난해 같은 분기=100", "National Accounts", ["^Indices of Gross Domestic Product$"], "^Indices of Gross Domestic Product.*Current Quarter", code=2, base=100, page="quarterData"),
    "CNIP": _s("규모 이상 공업 부가가치 증가율, 당월" + _gap, "^Industry$", ["^Growth Rate of Value-added of Industrial Enterprises above"], "Growth Rate \\(The sa"),
    "CNRETAIL": _s("사회소비품 소매총액 증가율, 당월" + _gap, "^Domestic Trade$", ["^Total Retail Sales of Consumer Goods$"], "^Total Retail Sales of Consumer Goods, Growth Rate \\("),
    "CNFAI": _s("고정자산투자(농가 제외) 누계 증가율. 1월은 발표하지 않는다", "^Investment in Fixed Assets", ["^Investment in Fixed Assets$"], "^Investment in Fixed Assets, Accumulated Growth"),
    "CNPMI": _s("제조업 구매관리자지수", _pmi, ["^Manufacturing Purchasing"], "^Manufacturing Purchasing Managers"),
    "CNPMINON": _s("비제조업 상무활동지수", _pmi, ["^Non-Manufacturing Purchasing"], "^Non-Manufacturing Business Activity Index"),
    "CNM1": _s("M1 증가율, 기간 말", _fin, ["^Money Supply$"], "^Money \\(M1\\).*Growth Rate"),
    "CNM2": _s("M2 증가율, 기간 말", _fin, ["^Money Supply$"], "\\(M2\\).*Growth Rate"),
    "CNEXP": _s("상품 수출액, 천 달러", _trade, ["^Total Value of Imports and Exports"], "^Total Value of Exports, Current Period", k=1e-5),
    "CNIMP": _s("상품 수입액, 천 달러", _trade, ["^Total Value of Imports and Exports"], "^Total Value of Imports, Current Period", k=1e-5),
    "CNTB": _s("상품 수출입 차액, 천 달러", _trade, ["^Total Value of Imports and Exports"], "^Balance of Imports and Exports, Current Period", k=1e-5),
    "CNHOUSE70": ("중국 국가통계국", house, _page + "mainMonthData", "70개 대·중도시 신축 상품주택 판매가격지수(지난해 같은 달=100)의 단순평균(자체 계산)"),
    "CNRES": ("IMF", reserves, "https://data.imf.org/en/datasets/IMF.STA:IRFCL", "국제준비자산(IRFCL) 외화준비자산, 금 제외"),
}


def probe():
    """기관끼리는 나란히, 한 기관 안에서는 차례로 받는다."""
    def one(name):
        src, fn, _, _ = SERIES[name]
        t0 = time.time()
        try:
            r = fn(datetime.now(CST).date() - timedelta(days=400))
            return True, f"OK   {name:10} {len(r):4}개  {r[-1][0]}  {r[-1][1]:.4f}  {time.time() - t0:.1f}초  {src}"
        except Exception as e:
            return False, f"FAIL {name:10} {type(e).__name__} {e}  {time.time() - t0:.1f}초  {src}"
    with ThreadPoolExecutor(4) as pool:
        groups = {}
        for name, v in SERIES.items():
            groups.setdefault(v[0], []).append(name)
        out = [r for g in pool.map(lambda names: [one(n) for n in names], groups.values()) for r in g]
    print("\n".join(line for _, line in out))
    good = sum(ok for ok, _ in out)
    print(f"{good}/{len(out)}개 수신")
    return 0 if good == len(out) else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(probe())
