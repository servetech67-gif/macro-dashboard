"""AI 분석: 화면의 값만 Anthropic API에 넘겨 범위별 해설을 만들고 data/ai.json에 저장한다.

python ai.py            예정 시각이 지났는데 아직 만들지 않은 범위만 만든다 (GitHub Actions가 부른다). 장이 쉰 날의 분석은 만들지 않는다
python ai.py ALL US     적은 범위를 지금 만든다 (ALL US KR JP EU CN)
만들기 직전에 지표를 새로 받는다. 받지 못하면 분석을 만들지 않고 마지막 분석을 그대로 둔다.
이 파일만 anthropic 패키지가 필요하다. 모델·요금표는 ai_config.json에서 바꾼다.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import update as u

CONFIG = json.loads((u.ROOT / "ai_config.json").read_text(encoding="utf-8"))
# 예정 시각(KST)과 분석할 장이 며칠 전 장인지. 미국·유럽 월~금 장은 한국 화~토에 다룬다. 종합은 전날 다섯 나라 장을 다룬다.
SCHEDULE = {"EU": (2, 40, 1), "US": (14, 10, 1), "ALL": (14, 20, 1), "KR": (19, 30, 0), "JP": (19, 30, 0), "CN": (19, 40, 0)}
COUNTRIES = ("US", "KR", "JP", "EU", "CN")
HOLIDAYS = json.loads((u.ROOT / "holidays.json").read_text(encoding="utf-8"))  # 평일 휴장일. 해마다 12월에 다음 해를 넣는다
FRESH = timedelta(minutes=20)  # 이보다 오래된 지표로는 분석하지 않고 먼저 새로 받는다
TITLE = {"ALL": "종합", "US": "미국", "KR": "한국", "JP": "일본", "EU": "유럽", "CN": "중국"}
SECTIONS = {
    "ALL": ["미국", "한국", "일본", "유럽", "중국", "글로벌 종합 환경", "환율·달러", "원자재", "주식시장", "디지털자산", "자금조달·유동성 전망"],
    "US": ["금리·통화정책", "신용", "물가", "고용·소비·경기", "주식시장", "자금조달·유동성 전망"],
    "KR": ["금리·신용", "환율·주식시장", "물가", "성장·대외거래", "가계부채·주택"],
    "JP": ["금리", "환율·주식시장", "성장·고용·경기", "통화"],
    "EU": ["금리", "환율", "물가", "성장·통화"],
    "CN": ["금리·환율", "물가", "성장·경기", "통화", "대외거래", "부동산"],
}
NO_DATA = {"ALL": {"예측시장": "글로벌 종합 환경"}}  # 화면에 자료가 없는 칸: AI에 묻지 않고 '자료 없음'으로 둔다
MAX_TRIES = 3  # 같은 예정분을 다시 시도하는 횟수


# ---------- 넘길 자료 ----------
def shown(v, dec):
    t = f"{abs(v):,.{dec}f}"
    return ("−" if v < 0 and re.search("[1-9]", t) else "") + t


def moved(card, days):
    """화면에 담긴 자료로 계산한 기간 변화. 월·분기 지표와 정책금리는 직전 변화만 쓴다."""
    if card["freq"] not in ("D", "W") or card["kind"] == "step":
        return None
    p = card["pts"]
    was = next((v for d, v in reversed(p) if d <= p[-1][0] - days), None)
    if was is None:
        return None
    if card["mode"] == "pct":
        return ((p[-1][1] / was - 1) * 100, 2, "%") if was > 0 else None
    return p[-1][1] - was, card["dec"], "%p" if card["mode"] == "pp" else card["unit"]


def signed(m):
    return ("+" if m[0] > 0 else "") + shown(m[0], m[1]) + m[2]


def material(payload, scope):
    """[(번호, 카드, 한 줄)]"""
    out = []
    for s in payload["sections"]:
        for g in s["groups"]:
            for c in g["cards"]:
                if c.get("pending") or c.get("err") or u.pc_only(c.get("ids")) or scope != "ALL" and c["code"] != scope:
                    continue
                p = c["pts"]
                step = (p[-1][1] / p[-2][1] - 1) * 100 if c["mode"] == "pct" and len(p) > 1 and p[-2][1] else p[-1][1] - p[-2][1] if len(p) > 1 else 0
                last = (c["chg"] if c["kind"] == "step" else step, 2 if c["mode"] == "pct" else c["dec"], {"pct": "%", "pp": "%p"}.get(c["mode"], c["unit"]))
                bits = [f"값 {shown(c['value'], c['dec'])}{c['unit']}", f"마지막 변경 {c['note']} {signed(last)}" if c["kind"] == "step" and c.get("note") else f"직전 대비 {signed(last)}"]
                bits += [f"{t} {signed(m)}" for t, d in (("1개월", 30), ("3개월", 91)) if (m := moved(c, d))]
                bits.append(f"기준일 {c['date']}")
                place = s["name"] if len(s["groups"]) == 1 else f"{s['name']}/{g['name']}"
                out.append((f"c{len(out) + 1}", c, f"{place} | {c['name']} | " + " | ".join(bits)))
    return out


# ---------- 숫자 검사 ----------
NAMES = re.compile(r"S&P ?500|70개 (?:대·중)?도시|닛케이 ?225|M[123]\b|G ?(?:7|20)\b|2017년 가격")
# 만기(10년)와 변화 기간(3개월)은 값이 아니라 이름이다. "3년 만에", "6개월 연속" 같은 주장은 숫자로 보고 검사한다.
TENOR = re.compile(r"(?<![\d.,])(?:(?:[1235]|10|20|30)년|[13]개월)(?! ?(?:만에|만의|연속|내내|째|뒤|후|안에|이내|[ㄱ-ㅎ]?\d+월| ?\d분기))")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def value(text):
    try:
        return Decimal(text.replace(",", "")).normalize()
    except InvalidOperation:
        return None


def dates(iso):
    """기준일 표기에서 쓸 수 있는 날짜 표현"""
    if m := re.fullmatch(r"(\d{4}) Q(\d)", iso):
        return {f"{m[1]}년 {m[2]}분기", f"{m[1]} Q{m[2]}", f"{m[2]}분기", f"{m[1]}년"}
    y, m, *d = iso.split("-")
    out = {iso, f"{y}년 {int(m)}월", f"{int(m)}월", f"{y}년"}
    if d:
        out |= {f"{y}년 {int(m)}월 {int(d[0])}일", f"{int(m)}월 {int(d[0])}일", f"{int(m)}/{int(d[0])}", f"{y}-{m}"}
    return out


DATE = re.compile(r"\d{4}-\d\d(?:-\d\d)?|\d{4}년(?: \d+월(?: \d+일)?| \d분기)?|\d{4} Q\d|\d+월(?: \d+일)?|\d+/\d+|\d분기")


def stray(text, refs, rows, names):
    """근거 지표에 없는 숫자·날짜 목록"""
    lines = [rows[r][1] for r in refs if r in rows]
    ok = {value(x) for line in lines for x in NUMBER.findall(TENOR.sub(" ", NAMES.sub(" ", line.split(" | ", 2)[-1])))}
    days = set().union(*(dates(rows[r][0]["date"]) for r in refs if r in rows and rows[r][0]),
                       *(dates(rows[r][0]["note"][:10]) for r in refs if r in rows and rows[r][0] and rows[r][0]["kind"] == "step" and rows[r][0].get("note")))
    for name in names:
        text = text.replace(name, " ")
    text = TENOR.sub(" ", NAMES.sub(" ", text))
    bad = [d for d in DATE.findall(text) if d not in days]
    return bad + [x for x in NUMBER.findall(DATE.sub(" ", text)) if value(x) not in ok]


CITE = re.compile(r"\s*[(\[]\s*(?:refs?\s*:?\s*)?((?:[cs]\d+[\s,·~]*)+)[)\]]")


def cite(body, rows):
    """글에 이름이 나온 지표를 근거에 넣는다. 나라마다 이름이 같은 지표는 어느 것인지 알 수 없어 넣지 않는다."""
    where = {}
    for i, (c, _) in rows.items():
        if c:
            where.setdefault(c["name"], []).append(i)
    for box in [body, *body["sections"].values(), *body["opportunities"], *body["threats"], *body["mixed"]]:
        for k in ("headline", "summary", "commentary", "text"):
            if k in box:  # 본문에 적은 (c12, s1) 꼴의 번호는 근거로 옮기고 지운다
                for group in CITE.findall(box[k]):
                    box["refs"] += [i for i in re.findall(r"[cs]\d+", group) if i not in box["refs"]]
                box[k] = CITE.sub("", box[k])
        text = " ".join(box.get(k, "") for k in ("summary", "commentary", "text"))
        for name in sorted(where, key=len, reverse=True):
            if name in text:
                text = text.replace(name, " ")
                if len(where[name]) == 1 and where[name][0] not in box["refs"]:
                    box["refs"].append(where[name][0])


def blocks(body):
    """검사할 (이름, 담긴 dict, 열쇠, 근거)"""
    yield "제목", body, "headline", []
    yield "요약", body, "summary", body["refs"]
    yield "종합 해설", body, "commentary", body["refs"]
    for t, s in body["sections"].items():
        yield t, s, "text", s["refs"]
    for k in ("opportunities", "threats", "mixed"):
        for i, s in enumerate(body[k]):
            yield f"{k}{i + 1}", s, "text", s["refs"]


def problems(body, rows, names):
    out = []
    for name, box, key, refs in blocks(body):
        if missing := [r for r in refs if r not in rows]:
            out.append(f"{name}: 없는 근거 번호 {', '.join(missing)}")
        if bad := stray(box[key], refs, rows, names):
            out.append(f"{name}: 근거 지표에 없는 숫자 {', '.join(bad[:6])}")
    return out


def prune(body, rows, names):
    """다시 써도 남은 문장은 뺀다. 제목·요약이 남지 않으면 실패로 본다."""
    cut = 0
    for name, box, key, refs in blocks(body):
        keep = [s for s in re.split(r"(?<=[.!?])\s+", box[key].strip()) if s and not stray(s, refs, rows, names)]
        cut += len(re.split(r"(?<=[.!?])\s+", box[key].strip())) - len(keep)
        box[key] = " ".join(keep)
        if not keep and name in ("제목", "요약"):
            raise RuntimeError(f"{name}이 숫자 검사를 통과하지 못했습니다")
    body["sections"] = {t: s for t, s in body["sections"].items() if s["text"]}
    for k in ("opportunities", "threats", "mixed"):
        body[k] = [s for s in body[k] if s["text"]]
    for box in [body, *body["sections"].values(), *body["opportunities"], *body["threats"], *body["mixed"]]:
        box["refs"] = [r for r in box["refs"] if r in rows]
    return cut


# ---------- 요청 ----------
SYSTEM = """당신은 금융 전문가가 읽는 거시경제 해설을 쓴다. 사용자가 준 표의 값만 근거로 쓴다.

규칙
- 한국어 존댓말로 간결하게 쓴다. 용어를 풀어 설명하지 않는다.
- 숫자는 표에 적힌 그대로만 쓴다. 반올림, 단위 바꾸기, 더하기·빼기, 어림수를 하지 않는다. 표에 없는 숫자, 목표치, 전망치, 과거 수치, 뉴스와 사건을 쓰지 않는다.
- 글에 숫자를 쓰면 그 지표의 번호를 같은 칸의 refs에 반드시 넣는다. 숫자를 쓰지 않은 칸에도 근거로 삼은 지표를 1~6개 넣는다.
- 날짜는 그 지표의 기준일만 쓴다. 지표마다 기준일이 다르므로 "오늘"이라고 쓰지 않는다. 기준일이 오래된 지표는 기준일을 함께 적는다.
- "마지막 변경"이 적힌 금리는 그 날짜에 바뀐 값이다. 날짜를 함께 적고, 기준일과 석 달 넘게 떨어져 있으면 최근 일처럼 쓰지 않는다. "동결"이라고 쓰지 않는다.
- 제목(headline)에는 숫자를 쓰지 않는다.
- 오르고 내린 방향은 표의 부호를 따른다. +는 상승, −는 하락이다.
- 표에 s1~s4가 있으면 미국 지표를 규칙으로 계산한 시장 상황과 점수다. 바꾸거나 다시 매기지 않고, 다른 나라의 상황으로 쓰지 않는다. 없으면 시장 상황 이름이나 점수를 말하지 않는다.
- 각 칸에는 그 칸의 주제에 맞는 지표만 쓴다. "1개월"과 "3개월" 변화는 방향이 다르면 섞어 말하지 않는다.
- 매수·매도 권유를 하지 않는다. 지표가 서로 다른 방향이면 그대로 밝힌다.
- 본문에 c12 같은 번호를 쓰지 않는다. 번호는 refs에만 넣는다.

분량
- sections에는 사용자가 적은 칸을 그 순서대로 빠짐없이 한 번씩 넣는다.
- summary 2~3문장, commentary 4~6문장, sections의 각 칸 2~4문장, opportunities·threats·mixed 각 2~4개를 한 문장씩."""


def schema(scope):
    def obj(props):
        return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    text, refs = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
    item = obj({"text": text, "refs": refs})
    return obj({"headline": text, "summary": text, "commentary": text, "refs": refs, "sections": {"type": "array", "items": obj({"title": {"type": "string", "enum": SECTIONS[scope]}, "text": text, "refs": refs})},  # 칸마다 따로 정의하면 형식이 너무 커서 거절된다
                "opportunities": {"type": "array", "items": item}, "threats": {"type": "array", "items": item}, "mixed": {"type": "array", "items": item}})


def cost(model, used):
    """예상 요금(달러). 요금표에 없는 모델이면 None"""
    p = CONFIG["prices"].get(model)
    if not p:
        return None
    long = used[0] > p.get("long_over", float("inf"))
    return (used[0] * p["long_input" if long else "input"] + used[1] * p["long_output" if long else "output"]) / 1e6


class Stop(RuntimeError):
    """하루 요금 한도를 넘어 그날 분석을 멈춘다"""


class NoCredit(RuntimeError):
    """크레딧이 부족해 API가 거절했다"""


def ask(client, scope, messages, spent):
    import anthropic
    today = u.ai_cost(datetime.now(u.KST))["today"] + sum(cost(CONFIG["model"], s) for s in spent)
    if today > u.ai_budget()["daily_limit"]:
        raise Stop("하루 요금 한도 초과")
    try:
        res = client.messages.create(model=CONFIG["model"], max_tokens=CONFIG["max_tokens"], system=SYSTEM, messages=messages,
                                     output_config={"effort": CONFIG["effort"], "format": {"type": "json_schema", "schema": schema(scope)}})
    except anthropic.AuthenticationError:
        raise RuntimeError("API 키가 올바르지 않습니다 (HTTP 401)") from None
    except anthropic.RateLimitError:
        raise RuntimeError("요청 한도 또는 월 사용 한도에 걸렸습니다 (HTTP 429)") from None
    except anthropic.APIStatusError as e:
        text = str(e.message).lower()
        if e.status_code == 402 or "credit balance" in text:
            raise NoCredit(f"크레딧 부족 (HTTP {e.status_code})") from None
        if "usage limits" in text:
            raise RuntimeError(f"Console에서 정한 사용 한도에 걸렸습니다 (HTTP {e.status_code})") from None
        raise RuntimeError(f"API 오류 (HTTP {e.status_code}): {str(e.message)[:200]}") from None
    except anthropic.APIConnectionError:
        raise RuntimeError("API에 연결하지 못했습니다") from None
    spent.append((res.usage.input_tokens + (res.usage.cache_read_input_tokens or 0) + (res.usage.cache_creation_input_tokens or 0), res.usage.output_tokens))
    if res.stop_reason != "end_turn":
        raise RuntimeError(f"응답이 완성되지 않았습니다 ({res.stop_reason})")
    text = next((b.text for b in res.content if b.type == "text"), "")
    return text, json.loads(text)


def analyze(client, payload, scope, spent):
    rule = payload["analysis"]["market"]
    table = material(payload, scope)
    if not table:
        raise RuntimeError("넘길 지표가 없습니다")
    rows = {i: (c, line) for i, c, line in table}
    if scope in ("ALL", "US"):  # 미국 지표로 계산한 점수라 다른 나라 해설에는 넘기지 않는다
        rows["s1"] = (None, f"규칙(미국 지표 기준) | 시장 상황 | {rule['name']}")
        for k, (name, score, level) in enumerate(rule["scores"], 2):
            rows[f"s{k}"] = (None, f"규칙(미국 지표 기준) | {name} | 값 {score}점 {level}")
    names = sorted({c["name"] for _, c, _ in table}, key=len, reverse=True)
    prompt = f"분석 범위: {TITLE[scope]}\n칸: {', '.join(SECTIONS[scope])}\n\n표 (번호 | 분류 | 지표 | 값과 변화 | 기준일)\n" + "\n".join(f"{i} | {line}" for i, (_, line) in rows.items())
    day, off = closed(datetime.now(u.KST)) if scope == "ALL" else (None, [])
    if off:
        prompt += f"\n\n휴장한 나라: {', '.join(TITLE[c] for c in off)}. 이 나라의 시세는 쉬기 전 장의 값이다. 새로 움직인 것처럼 쓰지 않는다."
    messages = [{"role": "user", "content": prompt}]
    for left in (2, 1, 0):
        text, body = ask(client, scope, messages, spent)
        body["sections"] = {s["title"]: {"text": s["text"], "refs": s["refs"]} for s in reversed(body["sections"]) if s["text"].strip()}
        lost = [t for t in SECTIONS[scope] if t not in body["sections"]]
        cite(body, rows)
        bad = [f"빠진 칸: {t}" for t in lost] + problems(body, rows, names)
        # 두 번째까지는 모두 고치게 하고, 세 번째는 제목·요약이 걸렸을 때만 부른다
        if not bad or not left or left == 1 and not any(b.startswith(("제목", "요약", "빠진 칸")) for b in bad):
            break
        u.log(f"AI {TITLE[scope]}: 숫자 검사 {len(bad)}건, 다시 씁니다" + ("" if u.on_actions() else f" ({'; '.join(bad)[:200]})"))  # Actions 로그는 누구나 볼 수 있다
        messages = messages[:1] + [{"role": "assistant", "content": text}, {"role": "user", "content": "아래 항목이 규칙에 어긋납니다. 표의 숫자와 refs를 맞춰 전체를 다시 쓰세요.\n" + "\n".join(bad[:40])}]
    if lost:
        raise RuntimeError(f"빠진 칸이 있습니다: {', '.join(lost)}")
    cut = prune(body, rows, names)
    if cut:
        u.log(f"AI {TITLE[scope]}: 검사를 통과하지 못한 문장 {cut}개를 뺐습니다")
    if scope in ("ALL", "US") and (late := us_late(payload, datetime.now(u.KST))):  # AI에 맡기지 않고 그대로 붙인다
        body["summary"] = f"{late} {body['summary']}"
    if off:
        body["summary"] = f"{korean(day)} 휴장: {', '.join(TITLE[c] for c in off)}. {body['summary']}"
        for c in off:
            if box := body["sections"].get(TITLE[c]):
                box["text"] = f"{korean(day)}은 휴장이었습니다. {box['text']}"

    def keys(refs):
        return list(dict.fromkeys(rows[r][0]["key"] for r in refs if rows[r][0]))
    sections = []
    for t in SECTIONS[scope]:
        if t in body["sections"]:
            sections.append({"title": t, "text": body["sections"][t]["text"], "refs": keys(body["sections"][t]["refs"])})
    for t, after in NO_DATA.get(scope, {}).items():
        at = next((i for i, s in enumerate(sections) if s["title"] == after), len(sections) - 1) + 1
        sections.insert(at, {"title": t, "none": "화면에 예측시장 자료가 없어 분석하지 않았습니다.", "refs": []})
    daily = [c["date"] for _, c, _ in table if c["freq"] == "D"]
    return {"n": len(table), "date": max(set(daily), key=lambda d: (daily.count(d), d)) if daily else max(c["asof"] for _, c, _ in table), "headline": body["headline"], "summary": body["summary"], "commentary": body["commentary"],
            "refs": keys(body["refs"]), "sections": sections, "market": {k: rule[k] for k in ("name", "line", "scores")},
            **{k: [{"text": s["text"], "refs": keys(s["refs"])} for s in body[k]] for k in ("opportunities", "threats", "mixed")}}


# ---------- 예정과 기록 ----------
def opened(country, day):
    """그날 장이 열리는가"""
    return day.weekday() < 5 and day.isoformat() not in HOLIDAYS[country]


def workday(scope, day):
    """한국 날짜 day에 분석을 만드는가: 다룰 장이 열렸는가. 종합은 다섯 나라 중 한 곳이라도 열렸으면 만든다."""
    day -= timedelta(days=SCHEDULE[scope][2])
    return any(opened(c, day) for c in (COUNTRIES if scope == "ALL" else [scope]))


def closed(now):
    """종합에서 다루는 날(전날, 주말이면 그 앞 금요일)과 그날 쉰 나라"""
    day = now.date() - timedelta(days=1)
    while day.weekday() > 4:
        day -= timedelta(days=1)
    return day, [c for c in COUNTRIES if not opened(c, day)]


def korean(day):
    return f"{day.month}월 {day.day}일"


def us_late(payload, now):
    """마지막으로 끝난 미국 장의 종가가 아직 없는 주가지수를 알리는 문장. 모두 있으면 빈 글"""
    day = (now - timedelta(hours=6)).date() - timedelta(days=1)
    while not opened("US", day):
        day -= timedelta(days=1)
    old = {}
    for s in payload["sections"]:
        for g in s["groups"]:
            for c in g["cards"]:
                if not c.get("pending") and (c["ids"] or [""])[0] in ("SP500", "NASDAQCOM", "DJIA") and c["date"] < day.isoformat():
                    old.setdefault(c["date"], []).append(c["name"])
    if not old:
        return ""
    return f"미국 {korean(day)} 종가가 아직 올라오지 않은 지수가 있습니다. " + ", ".join(f"{'·'.join(n)}: {korean(date.fromisoformat(d))} 종가 기준" for d, n in sorted(old.items())) + "입니다."


def renew(now):
    """분석 직전에 지표를 새로 받고 그 화면 자료를 돌려준다. 방금 받은 것이면 그대로 쓴다. 받지 못했으면 None"""
    for again in (False, True):
        p = u.previous()
        if p and p.get("failed") and now - datetime.fromisoformat(p["failed"]) < FRESH:
            return None
        if p and p.get("ts") and not p.get("failed") and now - datetime.fromtimestamp(p["ts"] / 1000, u.KST) < FRESH:
            return p
        if again or u.main():
            return None


def last_due(scope, now):
    h, m = SCHEDULE[scope][:2]
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    while t > now or not workday(scope, t.date()):
        t -= timedelta(days=1)
    return t


def due_times(now):
    """범위별 예정 시각(밀리초): 하루 넘게 지난 마지막 예정과 그 뒤 3주. 화면이 분석이 멈췄는지 볼 때 쓴다. 휴장일은 빠져 있다."""
    out = {}
    for scope in SCHEDULE:
        t = last_due(scope, now - timedelta(days=1))
        days = (t + timedelta(days=n) for n in range((now - t).days + 22))
        out[scope] = [int(d.timestamp() * 1000) for d in days if workday(scope, d.date())]
    return out


def due(results, now):
    """예정 시각 뒤에 만들지 않은 범위. 예약 실행이 늦거나 빠져도 다음 실행이 채운다. 장이 쉰 날은 건너뛴다."""
    out = []
    for scope in SCHEDULE:
        if not workday(scope, now.date()):
            continue
        t, r = last_due(scope, now).isoformat(timespec="minutes"), results.get(scope, {})
        if r.get("time", "") < t and not (r.get("tried") == t and r.get("tries", 0) >= MAX_TRIES):
            out.append(scope)
    return out


def record(now, scope, spent):
    """사용량을 쌓고 이번 요금을 돌려준다"""
    each = [cost(CONFIG["model"], s) for s in spent]
    u.ai_usage_add([f"{now:%Y-%m-%dT%H:%M},{scope},{CONFIG['model']},{a},{b},{c:.6f}" for (a, b), c in zip(spent, each)])
    return sum(each)


def mail(title, lines):
    """저장소에 이슈를 만들어 소유자를 부른다. GitHub가 소유자의 이메일로 이 내용을 보낸다."""
    repo, owner = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REPOSITORY_OWNER"]
    body = {"title": title, "body": "\n".join([f"@{owner}", "", *lines]), "assignees": [owner]}
    req = urllib.request.Request(f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{repo}/issues", json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github+json", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as res:
        res.read()


def alerts(now, stopped, nocredit):
    """보낼 알림을 정해 메일을 보낸다. 보내는 데 성공한 것만 data/ai_alerts.json에 적어 한 번씩만 가게 한다. 못 보낸 것이 있으면 False"""
    path = u.DATA / "ai_alerts.json"
    sent = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"below": [], "stopped": "", "nocredit": ""}
    c, budget, day = u.ai_cost(now), u.ai_budget(), f"{now:%Y-%m-%d}"
    under = [x for x in budget["below"] if c["left"] < x]
    # 저장소가 공개라 이슈와 로그에는 요금과 잔액을 적지 않는다
    money = ["", "예상 요금과 잔액은 PC에서 연 화면의 AI분석 맨 아래에 있습니다. 실제 잔액: https://platform.claude.com/settings/billing"]
    todo = []
    if new := [x for x in under if x not in sent["below"]]:
        todo.append(({"below": under}, f"AI분석 예상 잔액 {min(new):g}달러 아래", ["AI분석 예상 잔액이 기준 아래로 내려갔습니다.", *money, "", "충전한 뒤에는 PC의 ai_budget.json에서 charged에 충전액을 더하고 python ai.py --budget을 실행해 주세요."]))
    else:
        sent["below"] = under  # 충전해서 다시 올라간 기준은 다음에 또 알린다
    if stopped and sent["stopped"] != day:
        todo.append(({"stopped": day}, f"AI분석 중지: 하루 요금 {budget['daily_limit']:g}달러 초과", [f"오늘({day}) 요금이 한도를 넘어 남은 분석을 멈췄습니다. 다음 날 첫 실행 때 다시 시작합니다.", *money]))
    if nocredit and sent["nocredit"] != day:
        todo.append(({"nocredit": day}, "AI분석 실패: 크레딧 부족", ["크레딧 부족으로 분석을 만들지 못했습니다.", f"- 만들지 못한 분석: {', '.join(TITLE[s] for s in nocredit)}", *money]))
    if now.date() > date.fromisoformat(HOLIDAYS["until"]) - timedelta(days=30) and sent.get("holidays") != HOLIDAYS["until"]:
        todo.append(({"holidays": HOLIDAYS["until"]}, "AI분석 휴장일 표에 다음 해를 넣어 주세요", [f"holidays.json에 {HOLIDAYS['until']}까지만 있습니다. 그 뒤에는 휴장일에도 분석을 만듭니다."]))
    ok = True
    for mark, title, lines in todo:
        if not os.environ.get("GITHUB_ACTIONS"):
            u.log(f"메일 대상: {title} (PC에서는 보내지 않습니다)")
            continue
        try:
            mail(title, lines)
            sent |= mark
            u.log(f"메일 보냄: {title}")
        except (OSError, KeyError) as e:
            ok = False
            u.log(f"메일 실패: {title} ({'HTTP ' + str(e.code) if hasattr(e, 'code') else type(e).__name__})")
    u.write("data/ai_alerts.json", json.dumps(sent) + "\n")
    return ok


def push_budget():
    """ai_budget.json을 확인하고 GitHub Secret AI_BUDGET에 넣는다"""
    b = u.ai_budget()
    text = json.dumps({"charged": float(b["charged"]), "below": [float(x) for x in b["below"]], "daily_limit": float(b["daily_limit"])})
    subprocess.run(["gh", "secret", "set", "AI_BUDGET"], input=text.encode(), cwd=u.ROOT, check=True)
    u.local_cost()
    print("GitHub Secret AI_BUDGET에 반영했습니다")
    return 0


def main(argv):
    if "--budget" in argv:
        return push_budget()
    u.web_ai()  # PC에서 돌릴 때: 웹에서 이미 만든 것을 또 만들지 않는다
    now, results = datetime.now(u.KST), u.ai_results()
    scopes = [a.upper() for a in argv if a.upper() in SCHEDULE] or due(results, now)
    if not scopes:
        u.log("AI 분석: 만들 범위가 없습니다")
        try:
            return 0 if alerts(now, False, []) else 1  # 지난번에 못 보낸 잔액 알림이 있으면 다시 보낸다
        except RuntimeError as e:
            u.log(f"요금 확인 실패: {e}")
            return 1
    payload = renew(now)
    if not payload:  # 묵은 값으로 분석하지 않는다. 다음 실행이 다시 만든다
        u.log("AI 분석: 지표를 새로 받지 못해 만들지 않았습니다")
        return 1
    failed, notes, stopped, nocredit = [], [], False, []
    client = None
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=u.load_key("ANTHROPIC_API_KEY"), timeout=300, max_retries=4)
    except ImportError:
        why = "anthropic 패키지가 없습니다 (pip install anthropic)"
    except RuntimeError as e:
        why = str(e)
    if client and not (payload and payload.get("analysis")):
        client, why = None, "화면 자료가 없습니다"
    if CONFIG["model"] not in CONFIG["prices"]:  # 요금을 모르면 잔액과 하루 한도를 지킬 수 없다
        client, why = None, f"ai_config.json의 요금표에 {CONFIG['model']}이 없습니다"
    for scope in scopes:
        spent = []
        try:
            if not client:
                raise RuntimeError(why)
            results[scope] = {"time": datetime.now(u.KST).isoformat(timespec="minutes"), "model": CONFIG["model"], **analyze(client, payload, scope, spent)}
            line = f"AI {TITLE[scope]}: 완료"
        except Stop as e:  # 실패 횟수로 세지 않는다. 날이 바뀌면 다시 만든다
            stopped, line = True, f"AI {TITLE[scope]}: 멈춤 - {e}"
            results[scope] = {**results.get(scope, {}), "fail": now.isoformat(timespec="minutes")}
        except Exception as e:
            if isinstance(e, NoCredit):
                nocredit.append(scope)
            t, old = last_due(scope, now).isoformat(timespec="minutes"), results.get(scope, {})
            results[scope] = {**old, "fail": now.isoformat(timespec="minutes"), "tried": t, "tries": old.get("tries", 0) + 1 if old.get("tried") == t else 1}
            failed.append(scope)
            line = f"AI {TITLE[scope]}: 실패 - {e if isinstance(e, RuntimeError) else type(e).__name__}"
        if spent:
            one = record(datetime.now(u.KST), scope, spent)
            c = u.ai_cost(datetime.now(u.KST))
            if not u.on_actions():  # Actions 로그는 누구나 볼 수 있다
                line += f" · 입력 {sum(a for a, _ in spent):,} · 출력 {sum(b for _, b in spent):,} 토큰 · 예상 ${one:.4f} · {c['month']}월 누적 ${c['used']:.4f} · 예상 잔액 ${c['left']:.2f}"
        u.log(line)
        notes.append(line)
        u.write("data/ai.json", json.dumps(results, ensure_ascii=False, indent=0) + "\n")
    try:
        stopped = stopped or u.ai_cost(datetime.now(u.KST))["today"] > u.ai_budget()["daily_limit"]  # 마지막 분석에서 넘은 경우
        told = alerts(datetime.now(u.KST), stopped, nocredit)
    except RuntimeError as e:  # 요금 기록이나 설정을 읽지 못함
        told = False
        u.log(f"요금 확인 실패: {e}")
    u.local_cost()
    if payload:
        u.write("index.html", u.render(payload))
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as fp:
            fp.write("### AI 분석\n" + "".join(f"- {x}\n" for x in notes))
    return 1 if failed or not told else 0


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
