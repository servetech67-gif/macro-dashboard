"""AI 없이 규칙으로 계산하는 시장상황·지표분석·과거비교. 입력은 {시리즈: [(date, float)]}뿐이라 네트워크 없이 시험할 수 있다."""
import json
from bisect import bisect_left, bisect_right
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXTRA = ("DFEDTAR", "TOTRESNS")  # 화면 카드에는 없고 과거비교에만 쓰는 시리즈


class S:
    """날짜순 자료에서 '그날까지 나온 마지막 값'을 찾는다."""
    def __init__(self, rows):
        self.d, self.v = [r[0] for r in rows], [r[1] for r in rows]

    def at(self, day, stale=None):
        i = bisect_right(self.d, day) - 1
        return None if i < 0 or stale and (day - self.d[i]).days > stale else self.v[i]

    def since(self, day):
        i = bisect_left(self.d, day)
        return self.v[i:]

    def __bool__(self):
        return bool(self.d)

    @property
    def day(self):
        return self.d[-1]

    @property
    def last(self):
        return self.v[-1]

    def ago(self, days):
        return self.at(self.day - timedelta(days=days))


def clip(x, lo, hi):
    """lo에서 0, hi에서 100인 점수"""
    return max(0.0, min(100.0, (x - lo) / (hi - lo) * 100))


def rank(ordered, x):
    """백분위(0~100). 같은 값은 가운데로 센다."""
    return (bisect_left(ordered, x) + bisect_right(ordered, x)) / 2 / len(ordered) * 100


def band(x):
    return "높음" if x >= 67 else "보통" if x >= 34 else "낮음"


def n(x, d=2, sign=False):
    t = f"{x:+,.{d}f}" if sign else f"{x:,.{d}f}"
    return (t.lstrip("+-") if not any(c in "123456789" for c in t) else t).replace("-", "−")


# ---------- 시장상황 ----------
def past_peak(s, days=183, need=15):
    """최근 6개월 최고치(같으면 최근 날짜) 뒤의 관측일 수. need 이상이면 정점 통과."""
    i = bisect_left(s.d, s.day - timedelta(days=days))
    top = max(range(i, len(s.v)), key=lambda k: (s.v[k], k))
    return len(s.v) - 1 - top, s.v[top], s.d[top]


def drawdown(s, days=365):
    return (s.last / max(s.since(s.day - timedelta(days=days))) - 1) * 100


def state(x):
    return "경계" if x >= 67 else "주의" if x >= 34 else "안정"


def market(g):
    """g(id) -> S. 자료가 없는 항목은 빼고 나머지로 계산한다."""
    lead, now, bottom = [], [], []

    def add(to, name, ids, fn):
        ss = [g(i) for i in ids]
        if all(ss):
            score, text = fn(*ss)
            to.append({"name": name, "score": round(score), "state": state(score), "text": text, "date": min(s.day for s in ss).isoformat(), "key": "lv:" + ids[0]})

    def curve(s):
        low = min(s.since(s.day - timedelta(days=730)))
        return (70 if s.last < 0 else clip(1.0 - s.last, 0, 1) if low < 0 else clip(.5 - s.last, 0, 1) * .5,
                f"{n(s.last)}%p, " + ("역전 상태" if s.last < 0 else "최근 2년 안에 역전됐다가 풀림" if low < 0 else "최근 2년 역전 없음"))
    add(lead, "10년−2년 금리차", ["T10Y2Y"], curve)
    add(lead, "10년−3개월 금리차", ["T10Y3M"], curve)
    add(lead, "삼의 법칙", ["SAHMREALTIME"], lambda s: (clip(s.last, 0, .5), f"{n(s.last)} (침체 기준 0.50)"))

    def claims(s):
        a = [sum(s.v[i - 3:i + 1]) / 4 for i in range(max(3, len(s.v) - 52), len(s.v))]
        up = (a[-1] / min(a) - 1) * 100
        return clip(up, 0, 25), f"4주 평균 {n(a[-1] / 1000, 1)}천 건, 1년 저점보다 {n(up, 1)}% 높음"
    add(lead, "신규 실업수당 청구", ["ICSA"], claims)
    add(lead, "OECD 경기선행지수", ["USALOLITOAASTSAM"], lambda s: (clip(-(s.last - s.ago(183)), -.5, .7), f"{n(s.last)}, 6개월 전보다 {n(s.last - s.ago(183), 2, True)}"))
    add(lead, "하이일드 스프레드 3개월 변화", ["BAMLH0A0HYM2"], lambda s: (clip(s.last - s.ago(91), 0, 1.5), f"{n(s.last - s.ago(91), 2, True)}%p (현재 {n(s.last)}%p)"))
    add(lead, "2년물 − 실효금리", ["DGS2", "DFF"], lambda a, b: (clip(a.last - b.at(a.day), 0, 1.25), f"{n(a.last - b.at(a.day), 2, True)}%p, 시장은 " + ("인상" if a.last > b.at(a.day) else "인하") + " 쪽을 반영"))

    def spread(cap):
        def fn(s):
            years = min(5, (s.day - s.d[0]).days / 365.25)
            p = rank(sorted(s.since(s.day - timedelta(days=1826))), s.last)
            return clip(s.last, cap[0], cap[1]), f"{n(s.last)}%p, 최근 {years:.0f}년 범위의 {n(p, 0)}백분위"
        return fn
    add(now, "하이일드 스프레드", ["BAMLH0A0HYM2"], spread((3, 8)))
    add(now, "Baa 스프레드", ["BAA10Y"], spread((1.5, 4)))
    add(now, "VIX", ["VIXCLS"], lambda s: (clip(s.last, 14, 40), n(s.last)))
    add(now, "S&P 500 낙폭", ["SP500"], lambda s: (clip(-drawdown(s), 2, 25), f"1년 고점 대비 {n(drawdown(s), 1)}%"))
    add(now, "SOFR − 실효금리", ["SOFR", "DFF"], lambda a, b: (clip(a.last - b.at(a.day), 0, .3), f"{n(a.last - b.at(a.day), 2, True)}%p"))
    add(now, "지급준비금 3개월 변화", ["WRBWFRBL"], lambda s: (clip(-(s.last / s.ago(91) - 1) * 100, 0, 15), f"{n((s.last / s.ago(91) - 1) * 100, 1, True)}% (현재 {n(s.last / 100, 0)}억 달러)"))

    def check(name, ids, fn):
        ss = [g(i) for i in ids]
        if all(ss):
            ok, text = fn(*ss)
            bottom.append({"name": name, "ok": bool(ok), "text": text, "date": min(s.day for s in ss).isoformat(), "key": "lv:" + ids[0]})

    def fell(s):
        v = s.since(s.day - timedelta(days=365))
        top, worst = v[0], 0
        for x in v:
            top = max(top, x)
            worst = min(worst, x / top - 1)
        return worst * 100
    check("1년 안에 10% 이상 조정", ["SP500"], lambda s: (fell(s) <= -10, f"S&P 500 최대 낙폭 {n(fell(s), 1)}%"))
    check("S&P 500 200일 평균 위", ["SP500"], lambda s: (s.last > sum(s.v[-200:]) / 200, f"200일 평균과의 차이 {n((s.last / (sum(s.v[-200:]) / 200) - 1) * 100, 1, True)}%"))
    check("VIX 정점에서 30% 이상 하락", ["VIXCLS"], lambda s: (s.last <= past_peak(s)[1] * .7, f"6개월 최고 {n(past_peak(s)[1])} → {n(s.last)}"))
    for name, sid in (("하이일드", "BAMLH0A0HYM2"), ("Baa", "BAA10Y")):
        check(f"{name} 스프레드 정점 통과", [sid], lambda s: (past_peak(s)[0] >= 15, f"6개월 최고 {n(past_peak(s)[1])}%p ({past_peak(s)[2]}) 뒤 {past_peak(s)[0]}영업일 (기준 15)"))
    check("실업수당 청구 진정", ["ICSA"], lambda s: (sum(s.v[-4:]) <= sum(s.v[-17:-13]), f"4주 평균 {n(sum(s.v[-4:]) / 4000, 1)}천 건, 13주 전 {n(sum(s.v[-17:-13]) / 4000, 1)}천 건"))

    def cut(s):
        i = next((i for i in range(len(s.v) - 1, 0, -1) if s.v[i] != s.v[i - 1]), None)
        return i and s.v[i] < s.v[i - 1], f"마지막 변경 {s.d[i]} {'인하' if s.v[i] < s.v[i - 1] else '인상'}" if i else "변경 없음"
    check("연준 금리 인하", ["DFEDTARU"], cut)
    check("연준 자산 0.5% 이상 증가", ["WALCL"], lambda s: (s.last / s.ago(91) > 1.005, f"3개월 변화 {n((s.last / s.ago(91) - 1) * 100, 1, True)}%"))

    def mean(rows):
        return sum(r["score"] for r in rows) / len(rows) if rows else 0
    warn, stress, hits = mean(lead), mean(now), sum(b["ok"] for b in bottom)
    corrected = any(b["ok"] for b in bottom if b["name"].startswith("1년 안에"))
    floor = hits / len(bottom) * 100 * (1 if corrected else .4) if bottom else 0
    ff, two, ten, wal, res = g("DFF"), g("DGS2"), g("T10Y2Y"), g("WALCL"), g("WRBWFRBL")
    tight = bool(ff and two and two.last > ff.last + .25)
    if stress >= 67:
        name, line = ("바닥 탐색형", "시장 스트레스는 높지만 바닥 확인 신호가 늘고 있습니다.") if floor >= 50 else ("신용·유동성 위기형", "신용과 유동성 압박이 함께 나타나고 있습니다.")
    elif warn >= 67:
        name, line = "경기둔화 경계형", "현재 스트레스보다 앞서 움직이는 신호가 먼저 나빠졌습니다."
    elif stress >= 34:
        name, line = "스트레스 확대형", "신용·변동성·유동성 가운데 일부가 평소보다 나쁩니다."
    elif warn >= 34 and tight:
        name, line = "긴축 부담형", "현재 스트레스는 낮지만 추가 인상 기대가 선행 신호를 누르고 있습니다."
    elif warn >= 34:
        name, line = "선행 경계형", "현재 스트레스는 낮지만 선행 신호 일부가 나빠졌습니다."
    else:
        name, line = "정상·경기순환형", "선행 신호와 현재 스트레스가 모두 낮습니다."
    rates = []
    if ten:
        v, was = ten.last, ten.ago(91)
        rates.append(["장단기금리", f"10년−2년 {n(v)}%p, 3개월 전보다 {n(v - was, 2, True)}%p. " + ("역전 상태로 경기 둔화 신호입니다." if v < 0 else "차이가 좁아져 정책 부담이 커지는 쪽입니다." if v < was else "차이가 벌어지고 있습니다."), ten.day.isoformat()])
    if wal and res:
        a, b = (wal.last / wal.ago(91) - 1) * 100, (res.last / res.ago(91) - 1) * 100
        rates.append(["연준 유동성", f"연준 자산 3개월 {n(a, 1, True)}%, 지급준비금 {n(b, 1, True)}%. " + ("큰 변화가 없습니다." if abs(a) < .5 and abs(b) < .5 else "둘 다 늘어 유동성이 풀리고 있습니다." if a > 0 and b > 0 else "둘 다 줄어 유동성이 조여지고 있습니다." if a < 0 and b < 0 else "방향이 엇갈립니다."), wal.day.isoformat()])
    return {"name": name, "line": line, "scores": [["선행 경계", round(warn), band(warn)], ["시장 스트레스", round(stress), band(stress)], ["바닥 확인", round(floor), band(floor)]],
            "lead": lead, "now": now, "bottom": bottom, "hits": hits, "corrected": corrected, "rates": rates,
            "risks": sorted((r for r in lead + now if r["score"] >= 34), key=lambda r: -r["score"])}


# ---------- 지표분석 ----------
# (카드 키, 분류, 오르면 +1 우호 / −1 부담, 비중, 오를 때 뜻, 내릴 때 뜻)
IND = [
    ("lv:DFF", "금리", -1, .8, "단기 조달비용이 높아집니다", "단기 조달비용이 낮아집니다"),
    ("lv:DGS2", "금리", -1, 1.0, "정책금리 상승 기대가 커졌습니다", "정책금리 하락 기대가 커졌습니다"),
    ("lv:DGS10", "금리", -1, 1.2, "할인율이 높아져 자산 가격에 부담입니다", "할인율이 낮아져 자산 가격에 도움이 됩니다"),
    ("lv:DFII10", "금리", -1, 1.2, "실질 차입비용이 높아집니다", "실질 차입비용이 낮아집니다"),
    ("lv:T10Y2Y", "금리", 1, .8, "장단기 금리차가 벌어지고 있습니다", "장단기 금리차가 좁아지고 있습니다"),
    ("lv:BAMLH0A0HYM2", "신용", -1, 1.5, "저신용 기업의 자금 조달이 어려워집니다", "저신용 기업의 자금 조달이 쉬워집니다"),
    ("lv:BAA10Y", "신용", -1, 1.3, "투자등급 하단의 위험 보상이 커졌습니다", "투자등급 하단의 위험 보상이 줄었습니다"),
    ("lv:BAMLC0A0CM", "신용", -1, 1.0, "우량 회사채의 위험 보상이 커졌습니다", "우량 회사채의 위험 보상이 줄었습니다"),
    ("yoy:CPILFENS", "인플레이션", -1, 1.1, "근원 물가가 올라 금리 인하 여지가 줄어듭니다", "근원 물가가 내려 금리 인하 여지가 늘어납니다"),
    ("ann3:PCEPILFE", "인플레이션", -1, 1.2, "최근 물가 오름세가 빨라졌습니다", "최근 물가 오름세가 느려졌습니다"),
    ("lv:T10YIE", "인플레이션", -1, .9, "시장의 기대 물가가 높아졌습니다", "시장의 기대 물가가 낮아졌습니다"),
    ("lv:DCOILWTICO", "인플레이션", -1, .8, "에너지 비용이 물가를 밀어 올립니다", "에너지 비용 부담이 줄었습니다"),
    ("lv:WALCL", "유동성", 1, 1.1, "연준 자산이 늘어 유동성이 공급됩니다", "연준 자산이 줄어 유동성이 흡수됩니다"),
    ("lv:WRBWFRBL", "유동성", 1, 1.3, "은행권 여유자금이 늘었습니다", "은행권 여유자금이 줄었습니다"),
    ("lv:TSYTGA", "유동성", -1, 1.0, "재무부가 시중 자금을 흡수했습니다", "재무부 자금이 시중으로 풀렸습니다"),
    ("lv:RRPONTSYD", "유동성", 1, .6, "단기자금의 완충분이 늘었습니다", "단기자금의 완충분이 줄었습니다"),
    ("lv:DTWEXBGS", "유동성", -1, 1.0, "달러 강세로 해외 자금 여건이 조여집니다", "달러 약세로 해외 자금 여건이 풀립니다"),
    ("lv:SP500", "주식", 1, 1.5, "주가 상승 흐름입니다", "주가 하락 흐름입니다"),
    ("lv:NASDAQCOM", "주식", 1, 1.2, "기술주 상승 흐름입니다", "기술주 하락 흐름입니다"),
    ("lv:KOSPI", "주식", 1, 1.0, "국내 주가 상승 흐름입니다", "국내 주가 하락 흐름입니다"),
    ("lv:VIXCLS", "주식", -1, 1.3, "변동성이 커졌습니다", "변동성이 줄었습니다"),
]


def indicators(series, info):
    """series(키) -> S, info(키) -> {name, unit, dec, freq}. 영향(표준화한 3개월 변화·위치 × 비중)이 큰 순서"""
    out = []
    for key, group, good, weight, up, down in IND:
        s, meta = series(key), info(key)
        if not s or not meta or (s.day - s.d[0]).days < 400:
            continue
        price = meta["unit"][:1] != "%" and key != "lv:RRPONTSYD"  # 0에 가까운 잔액은 증감률이 뜻이 없다

        def move(days):
            was = s.ago(days)
            return None if was is None else (s.last / was - 1) * 100 if price and was > 0 else s.last - was
        five = s.day - timedelta(days=1826)
        hist = [(s.v[i] / w - 1) * 100 if price and w > 0 else s.v[i] - w for i in range(bisect_left(s.d, five), len(s.d)) if (w := s.at(s.d[i] - timedelta(days=91))) is not None]
        m1, m3 = move(30), move(91)
        sd = (sum(x * x for x in hist) / len(hist)) ** .5 or 1
        z = max(-3, min(3, m3 / sd))
        vals = sorted(s.since(five))
        pct, years = rank(vals, s.last), min(5, max(1, round((s.day - max(five, s.d[0])).days / 365.25)))
        stock = group == "주식" and good > 0
        dd = (s.last / max(s.v) - 1) * 100 if stock else None
        score = .6 * z + (.3 if dd > -5 else -.6 if dd < -10 else 0) if stock else good * (.6 * z + .4 * (pct - 50) / 25)
        tone = "우호" if score > .35 else "부담" if score < -.35 else "중립"
        flat = abs(z) < .15
        text = "3개월 전과 큰 차이가 없습니다" if flat else up if m3 > 0 else down
        where = f"고점 대비 {n(dd, 1)}%" if stock else f"{years}년 백분위 {n(pct, 0)}"
        level = "" if stock else "높은" if pct >= 80 else "낮은" if pct <= 20 else ""
        out.append({"key": key, "group": group, "tone": tone, "name": meta["name"], "value": s.last, "unit": meta["unit"], "dec": meta["dec"], "date": s.day.isoformat(),
                    "m1": m1, "m3": m3, "mu": "%" if price else "%p" if meta["unit"][:1] == "%" else meta["unit"], "where": where, "pos": round(max(0, 100 + dd) if stock else pct, 1),
                    "text": text + (f". {years}년 범위에서 {level} 수준입니다." if level else "."), "impact": round(abs(score) * weight, 3)})
    return sorted(out, key=lambda r: -r["impact"])


# ---------- 과거비교 ----------
def splice(old, new, k=1.0):
    """new가 시작되기 전은 old로 잇는다"""
    first = new[0][0]
    return [(d, v * k) for d, v in old if d < first] + new


def features(data):
    """(부문, 이름, 단위, 소수, 함수(날짜) -> 값)"""
    g = {k: S(v) for k, v in data.items()}
    none = S([])
    policy = S(splice(data.get("DFEDTAR", []), data["DFEDTARU"])) if data.get("DFEDTARU") else none
    reserves = S(splice(data.get("TOTRESNS", []), data["WRBWFRBL"], 1000)) if data.get("WRBWFRBL") else none

    def level(s, stale, k=1.0):
        return lambda d: None if (v := s.at(d, stale)) is None else v * k

    def change(s, days, stale, ratio=False):
        def fn(d):
            a, b = s.at(d, stale), s.at(d - timedelta(days=days), stale)
            return None if a is None or b is None else (a / b - 1) * 100 if ratio else a - b
        return fn

    def dd(s):
        tops, top = [], 0
        for v in s.v:
            top = max(top, v)
            tops.append(top)

        def fn(d):
            i = bisect_right(s.d, d) - 1
            return None if i < 0 or (d - s.d[i]).days > 10 else (s.v[i] / tops[i] - 1) * 100
        return fn
    hy, baa, wal, rrp, sp, nq = (g.get(k, none) for k in ("BAMLH0A0HYM2", "BAA10Y", "WALCL", "RRPONTSYD", "SP500", "NASDAQCOM"))
    return [
        ("금리", "정책금리", "%", 2, level(policy, 10)), ("금리", "정책금리 6개월 변화", "%p", 2, change(policy, 183, 10)),
        ("금리", "10년−2년 금리차", "%p", 2, level(g.get("T10Y2Y", none), 10)), ("금리", "10년 실질금리", "%", 2, level(g.get("DFII10", none), 10)),
        ("신용", "하이일드 스프레드", "%p", 2, level(hy, 10)), ("신용", "하이일드 스프레드 3개월 변화", "%p", 2, change(hy, 91, 10)),
        ("신용", "Baa 스프레드", "%p", 2, level(baa, 10)), ("신용", "Baa 스프레드 3개월 변화", "%p", 2, change(baa, 91, 10)),
        ("유동성", "연준 자산 6개월 변화", "%", 1, change(wal, 183, 14, True)), ("유동성", "지급준비금", "억 달러", 0, level(reserves, 60, .01)),
        ("유동성", "ON RRP", "억 달러", 0, level(rrp, 10, 10)),
        ("주식", "S&P 500 고점 대비 낙폭", "%", 1, dd(sp)), ("주식", "S&P 500 3개월 수익률", "%", 1, change(sp, 91, 10, True)),
        ("주식", "나스닥 고점 대비 낙폭", "%", 1, dd(nq)), ("주식", "나스닥 3개월 수익률", "%", 1, change(nq, 91, 10, True)),
    ]


GROUPS = ("금리", "신용", "유동성", "주식")


def compare(data, today, config=None):
    config = config or json.loads((HERE / "history_config.json").read_text(encoding="utf-8"))
    weeks = [today - timedelta(days=7 * i) for i in range((today - date(1971, 1, 1)).days // 7)][::-1]
    table = []
    for group, name, unit, dec, fn in features(data):
        pts = [(d, v) for d in weeks if (v := fn(d)) is not None]
        cur = fn(today)
        table.append((group, name, unit, dec, pts, sorted(v for _, v in pts), cur, pts[0][0] if pts else None))
    out = []
    for w in config["windows"]:
        a, b = date.fromisoformat(w["from"]), date.fromisoformat(w["to"])
        span = sum(a <= d <= b for d in weeks)
        rows, parts = [], {}
        for group, name, unit, dec, pts, ordered, cur, first in table:
            hit = [v for d, v in pts if a <= d <= b]
            row = {"group": group, "name": name, "unit": unit, "dec": dec, "now": cur, "then": None, "sim": None}
            if cur is None or len(hit) < span / 2:  # 구간의 절반도 채우지 못하는 지표는 계산에서 뺀다
                row["why"] = f"{first:%Y-%m}부터 있음" if first and first > a else "구간 자료 부족"
            else:
                p0, p1 = rank(ordered, cur), sum(rank(ordered, v) for v in hit) / len(hit)
                row |= {"then": sum(hit) / len(hit), "p0": round(p0), "p1": round(p1), "sim": round(100 - abs(p0 - p1), 1)}
                parts.setdefault(group, []).append(row["sim"])
            rows.append(row)
        sims = {g: sum(v) / len(v) for g, v in parts.items()}
        used = {g: w["weights"][g] for g in GROUPS if g in sims and w["weights"].get(g, 0) > 0}
        if not used:
            continue
        total = sum(sims[g] * k for g, k in used.items()) / sum(used.values())
        out.append({"name": w["name"], "from": w["from"], "to": w["to"], "text": w["text"], "total": round(total), "parts": [[g, round(sims[g]) if g in sims else None, w["weights"].get(g, 0)] for g in GROUPS], "rows": rows, "sort": total})
    return sorted(out, key=lambda r: -r["sort"])


def build(data, today, specs):
    """specs: {카드 키: (이름, 계산식, 단위, 소수)}"""
    series, cache = {k: S(v) for k, v in data.items()}, {}

    def calc(key):
        if key not in cache:
            try:
                cache[key] = S(specs[key][1].fn(data))
            except KeyError:
                cache[key] = S([])
        return cache[key]

    def info(key):
        return key in specs and {"name": specs[key][0], "unit": specs[key][2], "dec": specs[key][3]}
    ind = indicators(calc, info)
    return {"asof": today.isoformat(), "market": market(lambda i: series.get(i, S([]))), "ind": ind, "past": compare(data, today)}
