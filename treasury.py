"""미 재무부 국채발행 자료: 순차입 전망 발표문, 일일재무보고서(DTS), 입찰 공고.

세 출처를 따로 받아 data/에 쌓고, 하나가 실패하면 그 출처의 지표만 저장된 값으로 남긴다.
금액 단위: 발표문은 십억 달러, DTS는 백만 달러, 입찰 공고는 달러. 내보내는 값은 모두 억 달러다.
"""
import csv
import html
import io
import json
import re
import urllib.parse
from datetime import date, timedelta

HOME = "https://home.treasury.gov"
RECENT = HOME + "/policy-issues/financing-the-government/quarterly-refunding/most-recent-quarterly-refunding-documents"
ARCHIVE = HOME + "/policy-issues/financing-the-government/quarterly-refunding/quarterly-refunding-archives/quarterly-refunding-financing-estimates-by-calendar-year"
DTS = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/"
AUCTION = "https://www.treasurydirect.gov/TA_WS/securities/announced?format=json&days="
SINCE = date(2014, 1, 1)
MONTHS = "January February March April May June July August September October November December".split()

QRA_IDS, DTS_IDS, ANN_IDS = ("TSYPLAN", "TSYNEED", "TSYCASH"), ("TSYTGA", "TSYBILL", "TSYCPN"), ("TSYSCHED",)


def quarter(d):
    return date(d.year, (d.month - 1) // 3 * 3 + 1, 1)


def quarter_end(q):
    return quarter(q + timedelta(days=95)) - timedelta(days=1)


def day(text):
    m, d, y = re.fullmatch(r"(\w+) (\d+), (\d{4})", text).groups()
    return date(int(y), MONTHS.index(m) + 1, int(d))


def plain(raw):
    raw = re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", raw)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)).replace("\u200b", "")).replace(" ,", ",")


# ---------- 순차입 전망 발표문 ----------
MONEY = r"\$([\d,]+(?:\.\d+)?) (billion|trillion)"
SPAN = r"During the \w+ ?[-–—] ?(\w+) (\d{4}) quarter, (?:the )?Treasury "


def money(n, unit):
    return round(float(n.replace(",", "")) * (1000 if unit == "trillion" else 1), 3)


def statement(raw):
    """발표문 한 건 -> 발표일, 이번 분기·다음 분기 전망, 지난 분기 실적 (십억 달러)"""
    t = plain(raw)
    rel = day(re.search(rf"(?:{'|'.join(MONTHS)}) \d+, 20\d\d", t)[0])
    def q0(month, year):
        return quarter(date(int(year), MONTHS.index(month) + 1, 1)).isoformat()
    ahead = [(q0(m, y), money(a, au) * (-1 if verb == "pay down" else 1), money(c, cu)) for m, y, verb, a, au, c, cu in
             re.findall(SPAN + r"expects to (borrow|issue|pay down) " + MONEY + r"[^.$]*?cash balance of " + MONEY, t)]
    past = re.search(SPAN + r"(borrowed|issued|paid down|payed down) " + MONEY + r"[^.$]*?cash balance of " + MONEY, t)
    if len(ahead) != 2 or not past or ahead[0][0] != quarter(rel).isoformat():
        raise RuntimeError("발표문 형식이 달라졌습니다")
    m, y, verb, a, au, c, cu = past.groups()
    # 지난 발표의 전망을 되짚은 문장. 발표문이 PDF뿐인 분기(2015년 3분기)를 메울 때만 쓴다.
    before = re.search(r"In \w+ \d{4}, Treasury (?:had )?estimated[^$]*?" + MONEY + r"([^.$]*?)cash balance of " + MONEY, t)
    return {"rel": rel.isoformat(), "plan": ahead, "past": (q0(m, y), money(a, au) * (-1 if "down" in verb else 1), money(c, cu)),
            "before": before and (money(before[1], before[2]) * (-1 if "pay down" in before[3] else 1), money(before[4], before[5]))}


def links(raw, pattern):
    return [urllib.parse.urljoin(HOME, html.unescape(a)) for a, b in re.findall(r"""<a[^>]*?href=["']?([^"' >]+)[^>]*>(.*?)</a>""", raw, re.S)
            if re.match(pattern, plain(b).strip())]


def refunding(get, old):
    """저장된 발표문에 새 발표문만 더한다. old/반환: {"next": {...}, "docs": {주소: 발표문}}"""
    page = get(RECENT).decode("utf-8", "replace")
    out = {"next": {}, "docs": dict(old.get("docs", {}))}
    for block in plain(page).split("DOCUMENTS RELEASED")[1:]:
        when = re.search(r"next release is scheduled for (\w+ \d+, \d{4})", block)
        for key, title in (("estimate", "Financing Estimates"), ("policy", "Policy Statement:")):
            if when and title in block:
                out["next"][key] = day(when[1]).isoformat()
    newest = links(page, r"Financing Estimates")
    if not newest:
        raise RuntimeError("순차입 전망 발표문 링크를 찾지 못했습니다")
    if newest[0] not in out["docs"]:
        todo = [newest[0]]
        latest = max((d["rel"] for d in out["docs"].values()), default="")
        if latest < (date.today() - timedelta(days=130)).isoformat():  # 처음 받거나 한 분기 이상 건너뛰었을 때
            todo += [u for u in links(get(ARCHIVE).decode("utf-8", "replace"), r"[1-4]\w\w Quarter") if u not in newest]
        for url in todo:
            if url in out["docs"]:
                break
            if url.lower().endswith(".pdf"):
                continue
            out["docs"][url] = doc = statement(get(url).decode("utf-8", "replace"))
            if doc["rel"] < "2013-12":
                break
    return out


def outlook(docs, tga=()):
    """{분기: (발표일, 순차입 계획, 분기 말 TGA, 재정자금 필요액)}, 발표 시점별 목록 [(발표일, 분기, 순차입, TGA)]"""
    docs = sorted(docs.values(), key=lambda d: d["rel"])
    table, steps = {}, []
    for i, d in enumerate(docs):
        rel = date.fromisoformat(d["rel"])
        steps += [(rel, date.fromisoformat(q), b, c) for q, b, c in d["plan"]]
        q, borrow, cash = d["plan"][0]
        table[date.fromisoformat(q)] = (rel, borrow, cash, borrow - (cash - d["past"][2]))
        q = date.fromisoformat(d["past"][0])
        if i and q not in table and d["before"]:
            opening = docs[i - 1]
            b, c = d["before"]
            begin = next((x["past"][2] for x in docs if quarter(date.fromisoformat(x["past"][0]) + timedelta(days=95)) == q), None)
            if begin is None:  # 앞 분기 실적을 실은 발표문이 없으면 DTS의 분기 말 잔액
                begin = next((v / 1000 for t, v in reversed(tga) if t < q), None)
            if quarter(date.fromisoformat(opening["rel"]) + timedelta(days=95)) == q:
                table[q] = (q + timedelta(days=33), b, c, b - (c - begin) if begin is not None else None)
    return dict(sorted(table.items())), steps


def planned(steps, d):
    """그날까지 나온 발표 가운데 그 분기에 대한 가장 최근 전망 (순차입, 분기 말 TGA)"""
    q, hit = quarter(d), None
    for rel, sq, borrow, cash in steps:
        if sq == q and rel <= d:
            hit = borrow, cash
    return hit


# ---------- 일일재무보고서 ----------
def dts_pages(get, table, start, fields, extra=""):
    n, out = 1, []
    while True:
        q = urllib.parse.urlencode({"filter": f"record_date:gte:{start}{extra}", "fields": fields, "sort": "record_date", "page[size]": 10000, "page[number]": n}, safe=":,[]")
        body = json.loads(get(DTS + table + "?" + q))
        out += body["data"]
        if n >= body["meta"]["total-pages"]:
            return out
        n += 1


def amount(text):
    return None if text in (None, "", "null") else float(text)


def daily(get, start):
    """{시리즈: {날짜: 백만 달러}}. 국채는 시장성 국채만, 물가연동 원금 증가분과 연방금융은행은 뺀다."""
    out = {k: {} for k in DTS_IDS}
    for r in dts_pages(get, "operating_cash_balance", start, "record_date,account_type,close_today_bal,open_today_bal"):
        kind, close = r["account_type"], amount(r["close_today_bal"])
        if kind == "Treasury General Account (TGA) Closing Balance":
            value = amount(r["open_today_bal"])
        elif kind in ("Federal Reserve Account", "Treasury General Account (TGA)"):  # 2022년 4월 이전 표기
            value = close
        else:
            continue
        if value is not None:
            out["TSYTGA"][date.fromisoformat(r["record_date"])] = value
    for r in dts_pages(get, "public_debt_transactions", start, "record_date,transaction_type,security_type,security_type_desc,transaction_today_amt", ",security_market:eq:Marketable"):
        kind = r["security_type"]
        if kind.startswith("Federal Financing") or "Increment" in kind + str(r["security_type_desc"]):
            continue
        if kind not in ("Bills", "Notes", "Bonds") and not kind.startswith(("Inflation", "Floating", "Treasury")):
            raise RuntimeError(f"DTS에 모르는 종류가 있습니다: {kind}")
        d, v = date.fromisoformat(r["record_date"]), amount(r["transaction_today_amt"]) or 0
        both = out["TSYBILL"], out["TSYCPN"]
        for s in both:
            s.setdefault(d, 0)
        both[kind != "Bills"][d] += v if r["transaction_type"] == "Issues" else -v
    if not out["TSYTGA"] or not out["TSYBILL"]:
        raise RuntimeError("DTS 관측치 없음")
    return out


# ---------- 입찰 공고 ----------
FIELDS = ("cusip", "announced", "issue", "group", "term", "type", "offering", "maturing")


def announced(get, days):
    out = {}
    for r in json.loads(get(AUCTION + str(days))):
        if r.get("offeringAmount") and r.get("issueDate"):
            row = dict(zip(FIELDS, (r["cusip"], r["announcementDate"][:10], r["issueDate"][:10], "Bill" if r["securityType"] == "Bill" else "Coupon",
                                    r["securityTerm"], r["type"], r["offeringAmount"], r.get("privateHoldings") or "0")))
            out[row["cusip"], row["issue"]] = row
    return out


def scheduled(rows, after, until=None, known=None):
    """known일까지 공고됐고 after 뒤에 결제되는 발행액 − 같은 날 민간 만기액 (억 달러). 만기액은 같은 묶음에 한 번만 뺀다."""
    groups = {}
    for r in rows:
        issue = date.fromisoformat(r["issue"])
        if issue > after and (not until or issue <= until) and (not known or r["announced"] <= known.isoformat()):
            groups.setdefault((r["issue"], r["group"]), []).append(r)
    out = [(k[0], k[1], sum(float(r["offering"]) for r in g) / 1e8, float(max(g, key=lambda r: r["announced"])["maturing"]) / 1e8) for k, g in sorted(groups.items())]
    return sum(o - m for _, _, o, m in out), out


# ---------- 모으기 ----------
def collect(u):
    """u: update 모듈(get, load_rows, save_rows, write, DATA). 반환: 시리즈, 발표일, 오류, 카드 덧붙임, 판"""
    errors = {}

    def part(ids, fn, fallback):
        try:
            return fn()
        except Exception as e:
            errors.update(dict.fromkeys(ids, f"{type(e).__name__} {e}"))
            return fallback()

    def saved(name, empty):
        try:
            return json.loads((u.DATA / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty

    def get_qra():
        old = saved("qra.json", {})
        new = refunding(u.get, old)
        if new != old:
            u.write("data/qra.json", json.dumps(new, ensure_ascii=False, indent=0) + "\n")
        return json.loads(json.dumps(new))

    def get_dts():
        old = {s: dict(u.load_rows(s)) for s in DTS_IDS}
        start = min((max(o) for o in old.values()), default=SINCE) - timedelta(days=30) if all(old.values()) else SINCE
        for s, new in daily(u.get, start).items():
            rows = sorted({**{d: v for d, v in old[s].items() if d < start}, **new}.items())
            if rows != sorted(old[s].items()):
                u.save_rows(s, rows)
            old[s] = dict(rows)
        return old

    def read_ann():
        try:
            with open(u.DATA / "TSYANN.csv", encoding="utf-8", newline="") as fp:
                return {(r["cusip"], r["issue"]): r for r in csv.DictReader(fp)}
        except FileNotFoundError:
            return {}

    def get_ann():
        old = read_ann()
        rows = {**old, **announced(u.get, 21 if old else 200)}
        if rows != old:
            buf = io.StringIO()
            w = csv.DictWriter(buf, FIELDS, lineterminator="\n")
            w.writeheader()
            w.writerows(sorted(rows.values(), key=lambda r: (r["issue"], r["cusip"])))
            u.write("data/TSYANN.csv", buf.getvalue())
        return rows

    qra = part(QRA_IDS, get_qra, lambda: saved("qra.json", {}))
    dts = part(DTS_IDS, get_dts, lambda: {s: dict(u.load_rows(s)) for s in DTS_IDS})
    ann = list(part(ANN_IDS, get_ann, read_ann).values())
    if not qra or not all(dts.values()) or not ann:
        return {}, {}, errors, {}, None
    if bad := next((errors[i] for i in ("TSYTGA", "TSYPLAN") if i in errors), None):
        errors["TSYGAP"] = bad

    tga = sorted(dts["TSYTGA"].items())
    table, steps = outlook(qra["docs"], tga)
    last = max(dts["TSYBILL"])
    q = quarter(last)
    data = {s: sorted(v.items()) for s, v in dts.items()}
    for s, i, k in (("TSYPLAN", 1, 10), ("TSYCASH", 2, 10), ("TSYNEED", 3, 10)):
        data[s] = [(d, r[i] * k) for d, r in table.items() if d >= SINCE and r[i] is not None]
    data["TSYGAP"] = [(d, v / 100 - p[1] * 10) for d, v in tga if (p := planned(steps, d))]
    first = date.fromisoformat(min(r["announced"] for r in ann)) + timedelta(days=21)  # 이보다 앞은 공고가 다 있지 않다
    data["TSYSCHED"] = [(d, scheduled(ann, d, known=d)[0]) for d in sorted(dts["TSYBILL"]) if first <= d < last]
    data["TSYSCHED"].append((last, scheduled(ann, last)[0]))

    qrel = max(d["rel"] for d in qra["docs"].values())
    now_q = max(table)
    after = next(((sq, b, c) for r, sq, b, c in reversed(steps) if sq > now_q), None)

    def qname(d):
        return f"{d.year} Q{(d.month + 2) // 3}"

    def won(v, sign=False):
        return (("+" if v > 0 else "") if sign else "") + f"{v:,.0f}".replace("-", "−")
    borrow, cash = planned(steps, max(last, date.fromisoformat(qrel) if quarter(date.fromisoformat(qrel)) == q else last)) or (None, None)
    total, coming = scheduled(ann, last, quarter_end(q))
    every, _ = scheduled(ann, last)
    cum = sum(v for s in ("TSYBILL", "TSYCPN") for d, v in dts[s].items() if d >= q) / 100
    gap_day, gap = data["TSYGAP"][-1]
    end = quarter_end(quarter(gap_day))
    asof = f"기준일 {last}"
    extra = {
        "TSYPLAN": {"sub": after and f"다음 분기({qname(after[0])}) 전망 {won(after[1] * 10)}"},
        "TSYNEED": {"sub": "순차입 계획 − TGA 증감"},
        "TSYCASH": {"sub": after and f"{quarter_end(now_q)} 목표 · 다음 분기 말 {won(after[2] * 10)}"},
        "TSYTGA": {"day": f"기준일 {tga[-1][0]}"},
        "TSYGAP": {"day": f"기준일 {gap_day}", "sub": f"{'공급' if gap >= 0 else '흡수'} 압력 · 기한 {end}", "how": "현재 TGA − 분기 말 TGA 목표. 양수는 TGA가 줄어 유동성이 풀리는 공급 압력, 음수는 흡수 압력"},
        "TSYSCHED": {"day": asof, "sub": f"공고된 결제 예정분, 마지막 결제 {max(r['issue'] for r in ann)}", "how": "공고됐지만 아직 결제되지 않은 발행액 − 같은 날 민간 보유 만기액"},
    }
    month = {"day": asof, "sub": f"{last.month}월 1~{last.day}일 누계"}
    past = max((d["past"] for d in qra["docs"].values()), key=lambda p: p[0])
    pq = date.fromisoformat(past[0])
    check = sum(v for s in ("TSYBILL", "TSYCPN") for d, v in dts[s].items() if quarter(d) == pq) / 100
    panel = borrow is not None and {
        "title": f"{q.year % 100}년 {(q.month + 2) // 3}분기 순차입 추정", "asof": last.isoformat(), "plan": borrow * 10, "cum": cum,
        "left": borrow * 10 - cum, "link": RECENT, "next": qra["next"], "err": bool(errors),
        "basis": [
            f"누적 추정 = DTS 시장성 국채 발행 − 상환 ({q} ~ {last}). 단기국채 {won(sum(v for d, v in dts['TSYBILL'].items() if d >= q) / 100, True)}, 중장기국채 {won(sum(v for d, v in dts['TSYCPN'].items() if d >= q) / 100, True)}억 달러.",
            "연준 전액 차환 가정: 연준 만기분이 모두 같은 액수로 재발행된다고 보고, 총 순발행을 민간 순차입으로 쓴다. 연준이 상환받으면 실제 민간 순차입은 그만큼 크다.",
            "물가연동국채 원금 증가분, 비시장성 국채, 연방금융은행은 뺐다. 바이백 상환액은 DTS 상환에 들어 있다.",
            f"분기 계획은 {table[now_q][0]} 발표치, 분기 말 TGA {won(cash * 10)}억 달러 가정." if q == now_q else "분기 계획은 직전 발표의 다음 분기 전망치.",
            f"분기 말까지 공고된 결제 예정 순액 {won(total, True)}억 달러를 더하면 {won(cum + total)}억 달러로, 계획 대비 {won(cum + total - borrow * 10, True)}억 달러.",
            f"같은 방법으로 계산한 {qname(pq)}는 {won(check)}억 달러, 재무부 발표 실적은 {won(past[1] * 10)}억 달러.",
        ],
        "coming": [[d, "단기" if g == "Bill" else "중장기", round(o, 1), round(m, 1)] for d, g, o, m in coming]}
    updated = dict.fromkeys(QRA_IDS, qrel)
    return data, updated, errors, {**extra, "TSYBILL": month, "TSYCPN": month}, panel or None
