"""거시경제 모니터링: FRED 시리즈 -> 분류별 카드 -> index.html, status.json. 표준 라이브러리만 사용."""
import base64
import csv
import hashlib
import hmac
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import china
import signals
import treasury

ROOT = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
EPOCH = date(1970, 1, 1)
CALL_GAP = 0.6          # FRED 한도(분당 120회) 아래로 유지
RECENT_DAYS = 7         # 최근에 값이 바뀐 지표
MAX_FAIL = 0.2          # 이보다 많이 실패하면 전체 실패로 본다
DATA = ROOT / "data"     # 시리즈별 원자료(CSV, 받을 수 있는 가장 긴 기간)와 화면용 과거 자료(view/*.js)
VIEW_FROM = date(2014, 1, 1)  # 화면에서 볼 수 있는 가장 이른 날짜
EMBED_DAYS, EMBED_MIN = 380, 36  # index.html에 바로 담는 최근 자료: 약 1년, 최소 36개
OVERLAP_DAILY, OVERLAP = 30, 1100  # 이어 붙일 때 겹쳐 받는 일수(수정치 반영)


# ---------- 계산식: 시리즈 -> [(date, value)] ----------
def shift(d, months):
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    return date(y, m + 1, 1)


class F:
    """필요한 시리즈 이름과 계산 함수를 함께 갖는다."""
    def __init__(self, op, how, ids, fn):
        self.ids, self.fn, self.how = ids, fn, how
        self.key = op + ":" + "+".join(ids)


def lv(s, k=1):
    return F("lv", "발표값" + ("" if k == 1 else " (단위 환산)"), [s], lambda d: [(t, v * k) for t, v in d[s]])


def _change(rows, months):
    # 날짜로 맞춘다. 빠진 달이 있으면 그 점은 만들지 않는다.
    m = dict(rows)
    return [(t, (v / m[p] - 1) * 100) for t, v in rows if (p := shift(t, months)) in m]


def yoy(s):
    return F("yoy", "전년 동기 대비 증감률", [s], lambda d: _change(d[s], 12))


def mom(s):
    return F("mom", "전월 대비 증감률", [s], lambda d: _change(d[s], 1))


def qoq(s):
    return F("qoq", "전분기 대비 증감률", [s], lambda d: _change(d[s], 3))


def ann(s, n):
    return F(f"ann{n}", f"{n}개월 변화율의 연율 환산", [s], lambda d: [(t, ((1 + v / 100) ** (12 / n) - 1) * 100) for t, v in _change(d[s], n)])


def diff(s):
    def fn(d):
        m = dict(d[s])
        return [(t, v - m[p]) for t, v in d[s] if (p := shift(t, 1)) in m]
    return F("diff", "전월 대비 증감", [s], fn)


def _pair(a, b, op):
    def fn(d):
        m = dict(d[b])
        return [(t, op(v, m[t])) for t, v in d[a] if t in m]
    return fn


def ratio(a, b):
    return F("ratio", f"{a} ÷ {b}", [a, b], _pair(a, b, lambda x, y: x / y))


def plus(a, b, k=1):
    return F("plus", f"{a} + {b}", [a, b], _pair(a, b, lambda x, y: (x + y) * k))


def sub(a, b, k=1):
    return F("sub", f"{a} − {b}", [a, b], _pair(a, b, lambda x, y: (x - y) * k))


def spread(a, b):
    """10년물 − 2년물. 두 금리가 모두 있는 날짜만 계산한다."""
    f = sub(a, b)
    f.how, f.legs = f"10년물({a}) − 2년물({b}). 두 금리의 날짜가 같은 날만 계산", {a: "10년물", b: "2년물"}
    return f


def gap(ours, us):
    """미국 금리 − 그 나라 금리. 두 시장이 모두 열린 날만 계산한다."""
    f = F("gap", f"미국 10년물({us}) − 중국 10년물({ours}). 두 금리의 날짜가 같은 날만 계산", [ours, us], _pair(us, ours, lambda x, y: x - y))
    f.legs = {ours: "중국 10년물", us: "미국 10년물"}
    return f


def real(a, b, months):
    return F(f"real{months}", f"{a} ÷ {b}의 {'전년' if months == 12 else '전월'} 대비 증감률", [a, b], lambda d: _change(_pair(a, b, lambda x, y: x / y)(d), months))


def msum(*ids):
    """일별 순발행(백만 달러)을 달마다 더한다. 마지막 달은 그날까지의 누계."""
    def fn(d):
        out = {}
        for s in ids:
            for t, v in d[s]:
                out[t.replace(day=1)] = out.get(t.replace(day=1), 0) + v / 100
        return sorted(out.items())
    return F("msum", "DTS 시장성 국채 발행 − 상환의 월 합계 (물가연동 원금 증가분 제외)", list(ids), fn)


# ---------- 지표 목록: (이름, 계산식, 단위, 소수, 변화 표시) ----------
# 변화 표시: pct=증감률, abs=증감폭, step=마지막 변경 폭
P, A, T = "pct", "abs", "step"


# 한국은행 ECOS 시리즈: 이름 -> (통계표, 주기, 항목)
KR = {"FXKRW": ("731Y001", "D", "0000001"), "KOSPI": ("802Y001", "D", "0001000"), "KOSDAQ": ("802Y001", "D", "0089000"), "BOKRATE": ("722Y001", "D", "0101000"),
      "KTB2Y": ("817Y002", "D", "010195000"), "KTB10Y": ("817Y002", "D", "010210000"), "KRCORPAA": ("817Y002", "D", "010300000"),
      "KRCORPBBB": ("817Y002", "D", "010320000"), "KRCPI": ("901Y009", "M", "0"), "KRCPICORE": ("901Y010", "M", "DB"),
      "KRPPI": ("404Y014", "M", "*AA"), "KRXPDRAM": ("402Y016", "M", "30911201AA/D"), "KRXPFLASH": ("402Y016", "M", "30911202AA/D"),
      "KRM2": ("161Y006", "M", "BBHA00"), "KRHHCREDIT": ("151Y001", "Q", "1000000"),
      "KRCURACC": ("301Y013", "M", "000000")}
TRENDFORCE = ("TrendForce", "https://www.trendforce.com/price")
ICI = ("ICI", "https://www.ici.org/research/stats/mmf")
# 직접 입력하는 값은 이 PC의 화면에서만 보인다. manual_prices.csv와 data/manual.local.js는 저장소에 올리지 않고 index.html과 AI 분석에도 넣지 않는다.
# (카드 이름, CSV 지표명, 단위, 소수, 배수, 출처, 분류, 묶음, 앞 카드, 꼬리표, 며칠 넘으면 "입력 필요"). MMF는 ICI 표의 Total(십억 달러)을 그대로 적는다
MANUAL = [("D램 DDR5 16Gb 현물", "DDR5", "$/chip", 2, 1, TRENDFORCE, "원자재", "원자재", "천연가스 (헨리허브)", None, 8),
          ("낸드 512Gb TLC 현물", "NAND", "$/wafer", 2, 1, TRENDFORCE, "원자재", "원자재", "D램 DDR5 16Gb 현물", None, 8),
          ("MMF 총자산", "MMF", "억 달러", 0, 10, ICI, "미국", "유동성·자금", "외국 공공기관 미국채 보유액 (연준 수탁)", "글로벌", None)]


POINTS = {"CNPMI", "CNPMINON"}  # 단위는 없지만 변화를 %가 아니라 포인트로 보는 지표
SWITCHED = {"원·달러": "2026-12-28", "엔·달러": "2026-12-28", "달러·유로": "2026-12-28"}  # 출처를 FRED(연준 H.10)에서 바꾼 날. 과거 값도 새 출처로 다시 받았다
SUB = {"엔·달러": "계산",
       "70개 도시 신규 주택가격 전년비": "단순평균(자체 계산)",
       "D램 수출물가지수 (달러 기준)": "2020=100", "플래시메모리 수출물가지수 (달러 기준)": "2020=100"}  # 값 아래에 적는 말


B = "억 달러"
LAYOUT = [
    ("주식시장", None, [("주식시장", [
        ("S&P 500", lv("SP500"), "", 2, P), ("나스닥 종합", lv("NASDAQCOM"), "", 2, P),
        ("다우존스", lv("DJIA"), "", 2, P), ("닛케이 225", lv("NIKKEI225"), "", 2, P),
        ("VIX", lv("VIXCLS"), "", 2, A), ("코스피", lv("KOSPI"), "", 2, P), ("코스닥", lv("KOSDAQ"), "", 2, P)])]),
    ("환율·달러", None, [("환율·달러", [
        ("달러지수 (광의)", lv("DTWEXBGS"), "", 2, P), ("원·달러", lv("FXKRW"), "원", 1, P),
        ("엔·달러", lv("FXJPY"), "엔", 2, P), ("달러·유로", lv("FXEUR"), "달러", 4, P),
        ("위안·달러", lv("DEXCHUS"), "위안", 4, P)])]),
    ("원자재", None, [("원자재", [
        ("금 (월평균)", lv("IMFGOLD"), "$/oz", 2, P), ("은 (월평균)", lv("IMFSILVER"), "$/oz", 2, P), ("구리 (월평균)", lv("PCOPPUSDM"), "$/t", 0, P),
        ("WTI 원유", lv("DCOILWTICO"), "$/bbl", 2, P), ("브렌트유", lv("DCOILBRENTEU"), "$/bbl", 2, P), ("천연가스 (헨리허브)", lv("DHHNGSP"), "$/MMBtu", 2, P)])]),
    ("미국", "US", [
        ("통화정책", [
            ("기준금리 목표 상단", lv("DFEDTARU"), "%", 2, T), ("실효 연방기금금리", lv("DFF"), "%", 2, A),
            ("1년 기대인플레이션", lv("EXPINF1YR"), "%", 2, A),
            ("근원 PCE 3개월 연율", ann("PCEPILFE", 3), "%", 2, A), ("근원 PCE 6개월 연율", ann("PCEPILFE", 6), "%", 2, A)]),
        ("금리·신용", [
            ("국채 2년", lv("DGS2"), "%", 2, A), ("국채 10년", lv("DGS10"), "%", 2, A),
            ("국채 30년", lv("DGS30"), "%", 2, A), ("10년−2년 스프레드", lv("T10Y2Y"), "%p", 2, A),
            ("10년−3개월 스프레드", lv("T10Y3M"), "%p", 2, A), ("2년물 − 실효금리", sub("DGS2", "DFF"), "%p", 2, A),
            ("10년 기대인플레이션", lv("T10YIE"), "%", 2, A), ("10년 실질금리", lv("DFII10"), "%", 2, A),
            ("10년 텀프리미엄 (KW)", lv("THREEFYTP10"), "%", 2, A),
            ("투자등급 스프레드", lv("BAMLC0A0CM"), "%p", 2, A), ("투자등급 수익률", lv("BAMLC0A0CMEY"), "%", 2, A),
            ("Baa 스프레드", lv("BAA10Y"), "%p", 2, A),
            ("하이일드 스프레드", lv("BAMLH0A0HYM2"), "%p", 2, A), ("하이일드 수익률", lv("BAMLH0A0HYM2EY"), "%", 2, A)]),
        ("물가", [
            ("CPI 전년비", yoy("CPIAUCNS"), "%", 2, A), ("CPI 전월비", mom("CPIAUCSL"), "%", 2, A),
            ("근원 CPI 전년비", yoy("CPILFENS"), "%", 2, A), ("근원 CPI 전월비", mom("CPILFESL"), "%", 2, A),
            ("PCE 전년비", yoy("PCEPI"), "%", 2, A), ("PCE 전월비", mom("PCEPI"), "%", 2, A),
            ("근원 PCE 전년비", yoy("PCEPILFE"), "%", 2, A), ("근원 PCE 전월비", mom("PCEPILFE"), "%", 2, A),
            ("PPI 전년비", yoy("PPIFID"), "%", 2, A), ("PPI 전월비", mom("PPIFIS"), "%", 2, A),
            ("근원 PPI 전년비", yoy("PPICOR"), "%", 2, A), ("근원 PPI 전월비", mom("PPIFES"), "%", 2, A),
            ("반도체 수입물가지수", lv("IR21320"), "", 1, P), ("반도체 수출물가지수", lv("IQ21320"), "", 1, P)]),
        ("고용", [
            ("실업률", lv("UNRATE"), "%", 1, A), ("비농업 고용 증감", diff("PAYEMS"), "천 명", 0, A),
            ("신규 실업수당 청구", lv("ICSA", 1e-3), "천 건", 0, A), ("구인배율", ratio("JTSJOL", "UNEMPLOY"), "배", 2, A),
            ("시간당 임금 전년비", yoy("CES0500000003"), "%", 2, A), ("시간당 임금 전월비", mom("CES0500000003"), "%", 2, A),
            ("실질임금 전년비", real("CES0500000003", "CPIAUCSL", 12), "%", 2, A),
            ("실질임금 전월비", real("CES0500000003", "CPIAUCSL", 1), "%", 2, A),
            ("삼의 법칙 (실시간)", lv("SAHMREALTIME"), "", 2, A)]),
        ("소비·경기", [
            ("소매판매 전년비", yoy("RSAFS"), "%", 2, A), ("소매판매 전월비", mom("RSAFS"), "%", 2, A),
            ("미시간대 소비자심리", lv("UMCSENT"), "", 1, A), ("실질 PCE (2017년 가격)", lv("PCEC96", 1e-3), "조 달러", 3, P), ("실질 PCE 전월비", mom("PCEC96"), "%", 2, A),
            ("산업생산 전년비", yoy("INDPRO"), "%", 2, A), ("OECD 경기선행지수", lv("USALOLITOAASTSAM"), "", 2, A)]),
        ("성장·통화", [
            ("명목 GDP", lv("GDP", 1e-3), "조 달러", 3, P), ("실질 GDP 성장률 (연율)", lv("A191RL1Q225SBEA"), "%", 1, A),
            ("M2", lv("M2SL", 1e-3), "조 달러", 3, P), ("M2 전년비", yoy("M2SL"), "%", 2, A),
            ("M2 유통속도", lv("M2V"), "회", 3, A)]),
        ("미 재무부 국채발행", [
            ("국채 순차입 계획", lv("TSYPLAN"), B, 0, A), ("재정자금 필요액", lv("TSYNEED"), B, 0, A), ("TGA 잔고 전망", lv("TSYCASH"), B, 0, A),
            ("재무부 유동성 전망", lv("TSYGAP"), B, 0, A), ("재무부 TGA 잔액", lv("TSYTGA", .01), B, 0, A), ("국채 순발행 예정액", lv("TSYSCHED"), B, 0, A),
            ("국채 순발행 실적", msum("TSYBILL", "TSYCPN"), B, 0, A), ("단기국채 순발행", msum("TSYBILL"), B, 0, A), ("중장기국채 순발행", msum("TSYCPN"), B, 0, A),
            ("국채 순발행 (분기, 연율)", lv("BOGZ1FA313161105Q", .01), B, 0, A), ("단기국채 순발행 (분기, 연율)", lv("BOGZ1FA313161110Q", .01), B, 0, A),
            ("중장기국채 순발행 (분기, 연율)", lv("BOGZ1FA313161275Q", .01), B, 0, A)]),
        ("유동성·자금", [
            ("외국 공공기관 미국채 보유액 (연준 수탁)", lv("WMTSECL1", .01), B, 0, A),
            ("ON RRP 잔액", lv("RRPONTSYD", 10), B, 0, A), ("지급준비금 잔액", lv("WRBWFRBL", .01), B, 0, A),
            ("연준 자산총액", lv("WALCL", .01), B, 0, A), ("SOFR", lv("SOFR"), "%", 2, A),
            ("재무부 TGA (주간, 연준)", lv("WDTGAL", .01), B, 0, A), ("연준 보유 국채", lv("TREAST", .01), B, 0, A),
            ("연준 보유 단기국채", lv("WSHOBL", .01), B, 0, A), ("연준 보유 중장기국채", lv("WSHONBNL", .01), B, 0, A),
            ("연준 보유 MBS", lv("WSHOMCB", .01), B, 0, A), ("연준 역레포", lv("WLRRAL", .01), B, 0, A),
            ("FIMA 레포", lv("H41RESPPALGTRFNWW", .01), B, 1, A), ("MMF 총자산 (분기, 연준)", lv("MMMFFAQ027S", .01), B, 0, P)]),
        ("재정", [
            ("연방부채", lv("GFDEBTN", 1e-6), "조 달러", 3, P), ("연방부채/GDP", lv("GFDEGDQ188S"), "%", 1, A),
            ("월간 재정수지", lv("MTSDS133FMS", .01), B, 0, A), ("월간 세입", lv("MTSR133FMS", .01), B, 0, A),
            ("월간 세출", lv("MTSO133FMS", .01), B, 0, A), ("외국 전체 미국채 보유액", plus("FORTREASPOS99990", "FORTREASPOS99991", .01), B, 0, P),
            ("외국 공공기관 미국채 보유액 (TIC, 월)", lv("FORTREASPOS99990", .01), B, 0, P)])]),
    ("한국", "KR", [
        ("금리·신용", [
            ("한국은행 기준금리", lv("BOKRATE"), "%", 2, T), ("국고채 2년물", lv("KTB2Y"), "%", 3, A), ("국고채 10년", lv("KTB10Y"), "%", 3, A),
            ("국고채 10년−2년 스프레드", spread("KTB10Y", "KTB2Y"), "%p", 3, A),
            ("회사채 AA- 3년", lv("KRCORPAA"), "%", 3, A), ("회사채 BBB- 3년", lv("KRCORPBBB"), "%", 3, A),
            ("국채 10년 (월평균)", lv("IRLTLT01KRM156N"), "%", 2, A), ("3개월 금리 (월평균)", lv("IR3TIB01KRM156N"), "%", 2, A)]),
        ("물가", [("CPI 전년비", yoy("KRCPI"), "%", 2, A), ("근원 CPI 전년비", yoy("KRCPICORE"), "%", 2, A), ("PPI 전년비", yoy("KRPPI"), "%", 2, A),
                ("D램 수출물가지수 (달러 기준)", lv("KRXPDRAM"), "", 2, P), ("플래시메모리 수출물가지수 (달러 기준)", lv("KRXPFLASH"), "", 2, P)]),
        ("성장·통화", [
            ("실질 GDP 전년비", yoy("NGDPRSAXDCKRQ"), "%", 2, A), ("실질 GDP 전분기비", qoq("NGDPRSAXDCKRQ"), "%", 2, A),
            ("실업률", lv("LRHUTTTTKRM156S"), "%", 1, A), ("OECD 경기선행지수", lv("KORLOLITOAASTSAM"), "", 2, A),
            ("M2 전년비", yoy("KRM2"), "%", 2, A)]),
        ("대외거래", [
            ("수출", lv("XTEXVA01KRM667S", 1e-8), B, 0, P), ("수입", lv("XTIMVA01KRM667S", 1e-8), B, 0, P),
            ("무역수지", sub("XTEXVA01KRM667S", "XTIMVA01KRM667S", 1e-8), B, 0, A),
            ("경상수지", lv("KRCURACC", .01), B, 0, A)]),
        ("재정", [("정부부채/GDP", lv("QKRGAM770A"), "%", 1, A)]),
        ("가계부채·주택", [
            ("가계부채/GDP", lv("QKRHAM770A"), "%", 1, A), ("가계부채 잔액", lv("CRDQKRAHABIS", 1e-3), "조 원", 0, P),
            ("주택가격 전년비", lv("QKRN368BIS"), "%", 1, A), ("실질 주택가격 전년비", lv("QKRR368BIS"), "%", 1, A),
            ("가계신용", lv("KRHHCREDIT", 1e-3), "조 원", 0, P)])]),
    ("일본", "JP", [
        ("금리", [("일본은행 정책금리", lv("JPPOLICY"), "%", 2, T), ("콜금리 (월평균)", lv("IRSTCI01JPM156N"), "%", 2, A), ("국채 2년물", lv("JGB2Y"), "%", 3, A), ("국채 10년물", lv("JGB10Y"), "%", 3, A),
                ("국채 10년−2년 스프레드", spread("JGB10Y", "JGB2Y"), "%p", 3, A), ("국채 10년 (월평균)", lv("IRLTLT01JPM156N"), "%", 2, A)]),
        ("성장·고용·경기", [
            ("실질 GDP 전년비", yoy("JPNRGDPEXP"), "%", 2, A), ("실질 GDP 전분기비", qoq("JPNRGDPEXP"), "%", 2, A),
            ("실업률", lv("LRHUTTTTJPM156S"), "%", 1, A), ("OECD 경기선행지수", lv("JPNLOLITOAASTSAM"), "", 2, A)]),
        ("통화", [("일본은행 총자산", lv("JPNASSETS", 1e-4), "조 엔", 1, P)])]),
    ("유럽", "EU", [
        ("금리", [
            ("ECB 예금금리", lv("ECBDFR"), "%", 2, T), ("ECB 재융자금리", lv("ECBMRRFR"), "%", 2, T),
            ("독일 2년물", lv("DE2Y"), "%", 2, A), ("독일 10년물", lv("DE10Y"), "%", 2, A), ("독일 10년−2년 스프레드", spread("DE10Y", "DE2Y"), "%p", 2, A),
            ("프랑스 2년물", lv("FR2Y"), "%", 3, A), ("프랑스 10년물", lv("FR10Y"), "%", 3, A), ("프랑스 10년−2년 스프레드", spread("FR10Y", "FR2Y"), "%p", 3, A),
            ("독일 국채 10년 (월평균)", lv("IRLTLT01DEM156N"), "%", 2, A), ("프랑스 국채 10년 (월평균)", lv("IRLTLT01FRM156N"), "%", 2, A)]),
        ("물가", [
            ("유로존 HICP 전년비", yoy("CP0000EZ19M086NEST"), "%", 2, A),
            ("유로존 근원 HICP 전년비", yoy("00XEFDEZ19M086NEST"), "%", 2, A)]),
        ("성장·통화", [
            ("유로존 실질 GDP 전년비", yoy("CLVMNACSCAB1GQEA19"), "%", 2, A), ("유로존 실질 GDP 전분기비", qoq("CLVMNACSCAB1GQEA19"), "%", 2, A),
            ("ECB 총자산", lv("ECBASSETSW", 1e-6), "조 유로", 3, P)])]),
    ("중국", "CN", [
        ("금리", [
            ("LPR 1년", lv("CNLPR1Y"), "%", 2, T), ("국채 2년", lv("CN2Y"), "%", 2, A), ("국채 10년", lv("CN10Y"), "%", 2, A),
            ("국채 10년−2년 스프레드", spread("CN10Y", "CN2Y"), "%p", 2, A), ("미국−중국 10년 금리차", gap("CN10Y", "DGS10"), "%p", 2, A)]),
        ("물가", [("CPI 전년비", lv("CNCPI"), "%", 1, A), ("근원 CPI 전년비", lv("CNCPICORE"), "%", 1, A), ("PPI 전년비", lv("CNPPI"), "%", 1, A)]),
        ("성장·경기", [
            ("실질 GDP 전년비", lv("CNGDP"), "%", 1, A), ("산업생산 전년비", lv("CNIP"), "%", 1, A), ("소매판매 전년비", lv("CNRETAIL"), "%", 1, A),
            ("고정자산투자 전년비 (연초 이후 누계)", lv("CNFAI"), "%", 1, A), ("제조업 PMI", lv("CNPMI"), "", 1, A), ("비제조업 PMI", lv("CNPMINON"), "", 1, A)]),
        ("통화", [("M1 전년비", lv("CNM1"), "%", 1, A), ("M2 전년비", lv("CNM2"), "%", 1, A)]),
        ("대외거래", [
            ("수출", lv("CNEXP"), B, 0, P), ("수입", lv("CNIMP"), B, 0, P), ("무역수지", lv("CNTB"), B, 0, A),
            ("외환보유액 (금 제외)", lv("CNRES"), B, 0, P), ("미국채 보유액", lv("FORTREASPOS41408", .01), B, 0, P)]),
        ("부동산", [("70개 도시 신규 주택가격 전년비", lv("CNHOUSE70"), "%", 2, A)])]),
    ("가상자산", None, [("가상자산", [
        ("비트코인", lv("CBBTCUSD"), "달러", 0, P), ("이더리움", lv("CBETHUSD"), "달러", 0, P)])]),
]


NEW = set("""국채 순차입 계획|재정자금 필요액|TGA 잔고 전망|재무부 유동성 전망|재무부 TGA 잔액|국채 순발행 예정액|국채 순발행 실적
단기국채 순발행|중장기국채 순발행""".replace("\n", "|").split("|"))  # "NEW" 꼬리표
COUNTRY = {**dict.fromkeys("SP500 NASDAQCOM DJIA VIXCLS DTWEXBGS".split(), "US"), "NIKKEI225": "JP", "FXJPY": "JP",
           "FXKRW": "KR", "KOSPI": "KR", "KOSDAQ": "KR", "FXEUR": "EU", "DEXCHUS": "CN"}  # 나라별 구역 밖의 지표
SOURCE = [(re.compile(p), n) for p, n in [
    (r"SP500|DJIA", "S&P DJI"), (r"NASDAQCOM", "Nasdaq"), (r"NIKKEI", "Nikkei"), (r"VIXCLS", "Cboe"), (r"DCOIL|DHHNGSP", "EIA"),
    (r"PCOPP|NGDPRSAXDCKRQ", "IMF"), (r"EXPINF", "Cleveland Fed"), (r"SOFR|RRPONTSYD", "NY Fed"), (r"BAML", "ICE BofA"),
    (r"BAA10Y", "Moody's"), (r"QKR|CRDQKR", "BIS"), (r"T10Y|M2V|GFDEGDQ", "St. Louis Fed"), (r"CPI(AUC|LFE)|PPI|I[RQ]21320|UNRATE|PAYEMS|JTSJOL|UNEMPLOY|CES", "BLS"),
    (r"PCEPI|PCEC96|GDP$|A191", "BEA"), (r"ICSA", "미 노동부"), (r"SAHM", "Sahm"), (r"RSAFS", "Census"), (r"UMCSENT", "미시간대"),
    (r".*LOLITO|IR(LTLT|3TIB|STCI)|LRHU|XT(EX|IM)VA|SPASTT", "OECD"), (r"GFDEBTN|MTS|FORTREAS", "미 재무부"),
    (r"JPNRGDP", "일본 내각부"), (r"JPNASSETS", "일본은행"), (r"ECB", "ECB"), (r"CP0000|00XEF|CLVM", "Eurostat"), (r"CB(BTC|ETH)", "Coinbase"),
]]


def source(ids):
    if ids[0] in KR:
        return "한국은행 ECOS"
    names = [EXT[s][0] if s in EXT else next((n for p, n in SOURCE if p.match(s)), "Fed") for s in ids]
    return "·".join(dict.fromkeys(names))


# ---------- 수집 ----------
def load_key(want="FRED_API_KEY"):
    key = os.environ.get(want, "").strip()
    for env in (ROOT / ".env", ROOT.parent / ".env"):
        if not key and env.exists():
            for line in env.read_text(encoding="utf-8-sig").splitlines():
                name, _, value = line.partition("=")
                if name.strip() == want:
                    key = value.strip().strip("'\"")
    if not key:
        raise RuntimeError(f"{want}가 없습니다 (.env 또는 환경변수).")
    return key


_gate, _next = threading.Lock(), [0.0]


def call(path, key, **params):
    """오류 메시지에 키(URL)를 남기지 않는다."""
    url = f"https://api.stlouisfed.org/fred/{path}?" + urllib.parse.urlencode(
        {**params, "api_key": key, "file_type": "json"})
    for attempt in range(5):
        with _gate:
            wait = _next[0] - time.monotonic()
            _next[0] = max(time.monotonic(), _next[0]) + CALL_GAP
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(url, timeout=30) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise RuntimeError(f"FRED HTTP {e.code}") from None
            err = f"HTTP {e.code}"
        except (OSError, ValueError) as e:
            err = type(e).__name__
        if attempt < 4:
            time.sleep(5 * 2 ** attempt)
    raise RuntimeError(f"FRED 수신 실패 ({err})")


def load_rows(series):
    try:
        lines = (DATA / f"{series}.csv").read_text(encoding="utf-8").splitlines()[1:]
    except FileNotFoundError:
        return []
    return [(date.fromisoformat(d), float(v)) for d, v in (x.split(",") for x in lines)]


def save_rows(series, rows):
    write(f"data/{series}.csv", "date,value\n" + "".join(f"{d},{v!r}\n" for d, v in rows))


def ecos(series, start):
    """오류 메시지에 키(URL)를 남기지 않는다."""
    table, cycle, item = KR[series]
    stamp = {"D": lambda d: f"{d:%Y%m%d}", "M": lambda d: f"{d:%Y%m}", "Q": lambda d: f"{d.year}Q{(d.month + 2) // 3}"}[cycle]
    url = "https://ecos.bok.or.kr/api/StatisticSearch/" + "/".join(urllib.parse.quote(x, safe="/") for x in (  # 항목이 둘이면 A/B로 적는다
        load_key("ECOS_API_KEY"), "json", "kr", "1", "100000", table, cycle, stamp(start or date(1950, 1, 1)), stamp(date(2099, 12, 31)), item))
    for attempt in range(3):  # 여기서는 짧게만 다시 해 보고, 길게 막히면 build()가 간격을 두고 다시 받는다
        try:
            with urllib.request.urlopen(url, timeout=30) as res:
                body = json.load(res)
            break
        except (OSError, ValueError) as e:
            err = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
        if attempt == 2:
            raise RuntimeError(f"ECOS 수신 실패 ({err})")
        time.sleep(3 * 2 ** attempt)
    if "StatisticSearch" not in body:
        raise RuntimeError(f"ECOS {body.get('RESULT', {}).get('CODE')}")
    found = body["StatisticSearch"]
    if len(found["row"]) < found["list_total_count"]:
        raise RuntimeError("ECOS 응답이 잘렸습니다")

    def day(t):
        return date(int(t[:4]), int(t[5]) * 3 - 2, 1) if cycle == "Q" else date(int(t[:4]), int(t[4:6]), int(t[6:] or 1))
    return sorted((day(r["TIME"]), float(r["DATA_VALUE"])) for r in found["row"] if r["DATA_VALUE"] not in (None, "", "-"))


def get(url, **headers):
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **headers}), timeout=60) as res:
                return res.read()
        except OSError as e:
            err = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
        if attempt < 3:
            time.sleep(3 * 2 ** attempt)
    raise RuntimeError(f"수신 실패 ({err})")


def jgb(start, tenor="2年"):
    """일본 재무성: jgbcm.csv(이번 달) + 처음 받거나 이어지지 않을 때만 과거 전체 파일. 날짜는 연호(S·H·R)."""
    base, out = "https://www.mof.go.jp/jgbs/reference/interest_rate/", {}
    for name in (["jgbcm.csv"] if start else ["data/jgbcm_all.csv", "jgbcm.csv"]):
        rows, col = csv.reader(get(base + name).decode("cp932").splitlines()), None
        for r in rows:
            if tenor in r:
                col = r.index(tenor)
            elif col and (m := re.fullmatch(r"([SHR])(\d+)\.(\d+)\.(\d+)", r[0] if r else "")) and r[col] not in ("-", ""):
                out[date({"S": 1925, "H": 1988, "R": 2018}[m[1]] + int(m[2]), int(m[3]), int(m[4]))] = float(r[col])
    return sorted(out.items())


def bund(start, code="A610.000000WT0202"):
    """독일 연방은행: 최근 발행 2년물·10년물의 일별 수익률"""
    url = f"https://api.statistiken.bundesbank.de/rest/data/BBSSY/D.REN.EUR.{code}.A?format=csv&lang=en"
    rows = csv.reader(get(url + (f"&startPeriod={start}" if start else "")).decode("utf-8-sig").splitlines())
    return sorted((date.fromisoformat(r[0]), float(r[1])) for r in rows if len(r) > 1 and re.fullmatch(r"\d{4}-\d\d-\d\d", r[0]) and r[1] not in (".", ""))


def tec(start, n=2):
    """프랑스 중앙은행 Webstat: TEC 2, TEC 10. 무료 API 키(BDF_API_KEY)가 있어야 한다."""
    where = f'series_key="FM.D.FR.EUR.FR2.BB.FRMOYTEC{n}.HSTA"' + (f" and time_period_end>=date'{start}'" if start else "")
    url = "https://webstat.banque-france.fr/api/explore/v2.1/catalog/datasets/observations/exports/json/?" + urllib.parse.urlencode(
        {"select": "time_period_end,obs_value", "where": where})
    raw = json.loads(get(url, Authorization="Apikey " + load_key("BDF_API_KEY")))
    return sorted((date.fromisoformat(o["time_period_end"][:10]), float(o["obs_value"])) for o in raw if o["obs_value"] is not None)


def ecb(start, code):
    """유럽중앙은행 일별 기준환율. JPY는 같은 날의 엔/유로 ÷ 달러/유로로 계산한 엔/달러."""
    def one(cur):
        rows = csv.DictReader(get(f"https://data-api.ecb.europa.eu/service/data/EXR/D.{cur}.EUR.SP00.A?format=csvdata&detail=dataonly" + (f"&startPeriod={start}" if start else "")).decode("utf-8-sig").splitlines())
        return {date.fromisoformat(r["TIME_PERIOD"]): float(r["OBS_VALUE"]) for r in rows if r["OBS_VALUE"] not in ("", "NaN")}
    usd = one("USD")
    return sorted(usd.items()) if code == "USD" else sorted((t, round(v / usd[t], 4)) for t, v in one(code).items() if t in usd)


def imf(start, item):
    """IMF 1차 상품 가격(PCPS): 월평균, 달러/트로이온스"""
    raw = json.loads(get(f"https://api.imf.org/external/sdmx/2.1/data/IMF.RES,PCPS/G001.{item}.USD.M" + (f"?startPeriod={start:%Y-%m}" if start else ""), Accept="application/json"))
    times = next(d for d in raw["structure"]["dimensions"]["observation"] if d["id"] == "TIME_PERIOD")["values"]
    (one,) = raw["dataSets"][0]["series"].values()
    return sorted((date(int(t[:4]), int(t[6:]), 1), float(v[0])) for i, v in one["observations"].items() if v[0] is not None and (t := times[int(i)]["id"]))


# 그 밖의 공식 출처: 이름 -> (출처, 받는 함수, 원 자료 페이지, 자료 설명)
EXT = {
    "JGB2Y": ("일본 재무성", jgb, "https://www.mof.go.jp/jgbs/reference/interest_rate/", "국채금리정보 jgbcm.csv, 2년"),
    "JGB10Y": ("일본 재무성", lambda s: jgb(s, "10年"), "https://www.mof.go.jp/jgbs/reference/interest_rate/", "국채금리정보 jgbcm.csv, 10년"),
    "DE2Y": ("독일 연방은행", bund, "https://www.bundesbank.de/dynamic/action/en/statistics/time-series-databases/time-series-databases/745582/745582?tsId=BBSSY.D.REN.EUR.A610.000000WT0202.A", "BBSSY.D.REN.EUR.A610.000000WT0202.A, 최근 발행 2년물 일별 수익률"),
    "DE10Y": ("독일 연방은행", lambda s: bund(s, "A630.000000WT1010"), "https://www.bundesbank.de/dynamic/action/en/statistics/time-series-databases/time-series-databases/745582/745582?tsId=BBSSY.D.REN.EUR.A630.000000WT1010.A", "BBSSY.D.REN.EUR.A630.000000WT1010.A, 최근 발행 10년물 일별 수익률"),
    "FR10Y": ("프랑스 중앙은행", lambda s: tec(s, 10), "https://webstat.banque-france.fr/en/catalog/fm/FM.D.FR.EUR.FR2.BB.FRMOYTEC10.HSTA", "FM.D.FR.EUR.FR2.BB.FRMOYTEC10.HSTA, 10년 만기 고정 금리(TEC 10)"),
    "FXEUR": ("유럽중앙은행", lambda s: ecb(s, "USD"), "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/eurofxref-graph-usd.en.html", "EXR.D.USD.EUR.SP00.A, 일별 기준환율(1유로당 달러)"),
    "FXJPY": ("유럽중앙은행", lambda s: ecb(s, "JPY"), "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/eurofxref-graph-jpy.en.html", "EXR.D.JPY.EUR.SP00.A ÷ EXR.D.USD.EUR.SP00.A, 같은 날의 두 기준환율로 계산"),
    "IMFGOLD": ("IMF", lambda s: imf(s, "PGOLD"), "https://data.imf.org/en/datasets/IMF.RES:PCPS", "1차 상품 가격(PCPS) PGOLD, 월평균"),
    "IMFSILVER": ("IMF", lambda s: imf(s, "PSILVER"), "https://data.imf.org/en/datasets/IMF.RES:PCPS", "1차 상품 가격(PCPS) PSILVER, 월평균"),
    "FR2Y": ("프랑스 중앙은행", tec, "https://webstat.banque-france.fr/en/catalog/fm/FM.D.FR.EUR.FR2.BB.FRMOYTEC2.HSTA", "FM.D.FR.EUR.FR2.BB.FRMOYTEC2.HSTA, 2년 만기 고정 금리(TEC 2)"),
}
PC_ONLY = {"FR2Y", "FR10Y"}  # 재배포가 금지된 자료(CNO-TEC). 이 PC의 화면에서만 보이고 웹, 앱, AI 분석에는 넣지 않는다
EXT |= china.SERIES
EXT["JPPOLICY"] = ("BIS", lambda s: china.policy("JP", date(1998, 9, 9), s), "https://data.bis.org/topics/CBPOL",
                   "정책금리 WS_CBPOL D.JP (무담보 콜금리 유도 목표. 0~0.1% 목표는 0.05%로 적고, 정책금리가 없던 2013-04~2016-09는 값이 없다)")
_dts = ("미 재무부 DTS", None, "https://fiscaldata.treasury.gov/datasets/daily-treasury-statement/")
_qra = ("미 재무부 순차입 전망", None, treasury.RECENT, "분기별 Financing Estimates 발표문")
EXT |= {**dict.fromkeys(treasury.QRA_IDS, _qra), "TSYTGA": (*_dts, "일일재무보고서, TGA 마감 잔액"), "TSYBILL": (*_dts, "일일재무보고서, 시장성 국채 발행·상환"),
        "TSYCPN": (*_dts, "일일재무보고서, 시장성 국채 발행·상환"), "TSYGAP": ("미 재무부", None, _dts[2], "DTS의 TGA 마감 잔액, 순차입 전망 발표문의 분기 말 잔고"),
        "TSYSCHED": ("미 재무부 입찰 공고", None, "https://www.treasurydirect.gov/auctions/announcements-data-results/", "TreasuryDirect 입찰 공고의 발행 예정액과 민간 만기액")}


def observations(series, key, start=None):
    if series in EXT:
        return EXT[series][1](start)
    if series in KR:
        return ecos(series, start)
    more = {"observation_start": start.isoformat()} if start else {}
    raw = call("series/observations", key, series_id=series, **more)["observations"]
    return sorted((date.fromisoformat(o["date"]), float(o["value"])) for o in raw if o["value"] != ".")


def fetch(series, key, meta):
    """저장된 자료 뒤에 새 날짜만 이어 붙인다. 최근 구간은 겹쳐 받아 수정치를 반영하고,
    겹친 구간의 맨 앞 값까지 바뀌었으면(기준 개편 등) 그 시리즈만 전체를 다시 받는다."""
    rows, stamp = load_rows(series), None
    if series not in MARKET and series not in KR and series not in EXT:  # 시세가 아닌 지표는 발표일을 함께 받는다(ECOS는 발표일을 주지 않는다)
        stamp = call("series", key, series_id=series)["seriess"][0]["last_updated"]
        if rows and meta.get(series) == stamp:
            return rows, stamp[:10]  # 새 발표 없음
    start = rows[-1][0] - timedelta(days=OVERLAP_DAILY if series in DAILY else OVERLAP) if rows else None
    got = observations(series, key, start)
    if rows and got:
        have = dict(rows)
        first = next((r for r in got if r[0] in have), None)
        if first is None or have[first[0]] != first[1]:
            got = observations(series, key)
    if not got:
        raise RuntimeError("관측치 없음")
    new = [r for r in rows if r[0] < got[0][0]] + got  # FRED가 더 이상 주지 않는 옛 값은 남긴다
    if series in EXT:  # 월이 바뀔 때 두 파일 사이가 잠시 비어도 이미 받은 날은 지우지 않는다
        new = sorted({**dict(rows), **dict(got)}.items())
    if len(new) < 2:
        raise RuntimeError("관측치 없음")
    if new != rows:
        save_rows(series, new)
    if stamp:
        meta[series] = stamp
    return new, stamp and stamp[:10]


# ---------- 카드 ----------
def freq(rows):
    gaps = sorted((b[0] - a[0]).days for a, b in zip(rows[-13:], rows[-12:]))
    g = gaps[len(gaps) // 2]
    return "D" if g < 5 else "W" if g < 15 else "M" if g < 45 else "Q"


def label(d, f):
    return f"{d.year} Q{(d.month + 2) // 3}" if f == "Q" else d.strftime("%Y-%m" if f == "M" else "%Y-%m-%d")


def view(key, pts):
    """과거로 밀 때 불러오는 파일. file://에서도 읽히도록 JSON이 아니라 스크립트로 둔다."""
    name = "data/view/" + re.sub(r"[^A-Za-z0-9]+", "_", key) + ".js"
    text = f"mm({json.dumps(key)},[\n" + ",\n".join(f"[{t},{v}]" for t, v in pts) + "\n])\n"
    try:
        same = (ROOT / name).read_text(encoding="utf-8") == text
    except FileNotFoundError:
        same = False
    if not same:
        write(name, text)
    return name


def card(spec, data, updated, code, yahoo):
    name, formula, unit, dec, kind = spec
    rows = formula.fn(data)
    if len(rows) < 2:
        raise RuntimeError("계산 결과 없음")
    f = freq(rows)
    last, prev, note = rows[-1], rows[-2], ""
    if kind == "step":
        i = next((i for i in range(len(rows) - 1, 0, -1) if rows[i][1] != rows[i - 1][1]), None)
        prev = rows[i - 1] if i else last
        note = f"{rows[i][0]} {'인상' if rows[i][1] > prev[1] else '인하'}" if i else ""
    chg = (last[1] / prev[1] - 1) * 100 if kind == "pct" and prev[1] else last[1] - prev[1]
    pts = [[(t - EPOCH).days, round(v, dec + 2)] for t, v in rows if t >= VIEW_FROM]
    keep = max(EMBED_MIN, sum(t > (last[0] - EPOCH).days - EMBED_DAYS for t, _ in pts))
    mode = "pp" if unit[:1] == "%" else "abs" if formula.ids[0] in POINTS or sum(v <= 0 for _, v in pts) > len(pts) * .01 else "pct"
    early = next((yahoo[s] for s in formula.ids if s in yahoo), None)
    rel = max((updated[s] for s in formula.ids if updated.get(s)), default=None)
    return {"key": formula.key, "ids": formula.ids, "how": formula.how, "src": source(formula.ids), "site": EXT[formula.ids[0]][2:] if formula.ids[0] in EXT else None, "ecos": ["/".join(KR[s]) for s in formula.ids if s in KR],
            "code": code or COUNTRY.get(formula.ids[0]), "name": name, "unit": unit, "dec": dec, "kind": kind, "freq": f, "market": formula.ids[0] in MARKET,
            "value": round(last[1], 6), "chg": round(chg, 6), "date": label(last[0], f), "note": note, "rel": rel,
            "moved": rows[-1][1] != rows[-2][1],
            "asof": last[0].isoformat(),
            "mode": mode, "early": early, "total": len(pts), "from": pts[0][0],
            "more": view(formula.key, pts) if len(pts) > keep else None, "pts": pts[-keep:]}


def manual_rows():
    """manual_prices.csv(날짜,지표,값) -> {지표: [(date, value)]}, 읽지 못한 줄 목록. 엑셀이 바꾼 인코딩과 날짜 모양도 읽는다."""
    out, bad = {}, []
    try:
        raw = (ROOT / "manual_prices.csv").read_bytes()
    except FileNotFoundError:
        return {}, []
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp949", "replace")
    names = {v[1] for v in MANUAL}
    for n, row in enumerate(csv.reader(text.splitlines()), 1):
        cells = [c.strip() for c in row]
        if n == 1 or not any(cells):
            continue
        try:
            y, m, d = map(int, re.findall(r"\d+", cells[0]))
            day, name, value = date(y, m, d), cells[1].upper(), float(cells[2].replace(",", "").lstrip("$"))
            if y < 2000 or day > datetime.now(KST).date() or name not in names or not 0 < value < math.inf:
                raise ValueError
            out.setdefault(name, {})[day] = value  # 같은 날짜는 아래 줄이 이긴다
        except (ValueError, IndexError):
            bad.append(f"manual_prices.csv {n}행")
    return {k: sorted(v.items()) for k, v in out.items()}, bad


def local_manual():
    """직접 입력한 값의 카드를 data/manual.local.js에 쓴다. 파일이 없는 곳(웹)에서는 아무것도 하지 않는다."""
    if not (ROOT / "manual_prices.csv").exists():
        return
    rows, bad = manual_rows()
    for b in bad:
        log(f"읽지 못함: {b}")
    out = []
    for name, kind, unit, dec, k, (src, url), sec, grp, after, tag, limit in MANUAL:
        card = {"name": name, "unit": unit, "code": None if sec == "원자재" else "US", "src": src, "url": url, "manual": True}
        card |= {"tag": tag} if tag else {}
        r = [(t, round(v * k, 6)) for t, v in rows.get(kind, [])]
        if not r:
            card |= {"pending": True, "why": "manual_prices.csv 입력 대기"}
        else:
            if dec:  # 소수를 더 길게 적은 값이 있으면 그 자릿수로 보인다
                dec = max(dec, *(len(str(v).partition(".")[2]) for _, v in r))
            day, value = r[-1]
            card |= {"day": f"기준일 {day}"} if src == "ICI" else {}
            card |= {"limit": limit} if limit else {}
            card |= {"key": "man:" + kind, "ids": [], "how": "manual_prices.csv에 직접 입력한 값. 이 PC의 화면에서만 보인다", "dec": dec, "kind": P,
                     "freq": "W", "market": False, "value": value, "chg": 0, "date": day.isoformat(), "note": "", "rel": day.isoformat(),
                     "mode": "pct", "total": len(r), "from": (r[0][0] - EPOCH).days, "more": None, "moved": len(r) > 1 and value != r[-2][1], "asof": day.isoformat(), "pts": [[(t - EPOCH).days, v] for t, v in r]}
        out.append({"sec": sec, "grp": grp, "after": after, "card": card})
    write("data/manual.local.js", f"window.mmManual={json.dumps({'cards': out, 'bad': bad}, ensure_ascii=False, separators=(',', ':'))}\n")


def pc_only(ids):
    return not PC_ONLY.isdisjoint(ids or ())


ECOS_WAITS = (60, 120, 180)  # 한국은행이 잠깐 막혔을 때 다시 받기까지 쉬는 시간(초)


def ecos_again(errors, one):
    """한국은행 수신 실패를 간격을 두고 다시 받는다. 하나를 먼저 받아 보고, 풀렸을 때만 나머지를 받는다."""
    for wait in ECOS_WAITS:
        left = sorted(s for s in errors if s in KR and "수신 실패" in errors[s])
        if not left:
            return
        log(f"한국은행 {len(left)}개 수신 실패, {wait}초 뒤 다시 받습니다")
        time.sleep(wait)
        errors.pop(left[0])
        one(left[0])
        if left[0] in errors:
            continue
        for s in left[1:]:
            errors.pop(s)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, left[1:]))


def build(key, now):
    layout = [(t, code, [(g, [c for c in cs if not (on_actions() and c[1] and pc_only(c[1].ids))]) for g, cs in gs]) for t, code, gs in LAYOUT]
    ids = sorted({s for _, _, gs in layout for _, cs in gs for c in cs if c[1] for s in c[1].ids if not s.startswith("TSY")} | set(signals.EXTRA))
    try:
        meta = json.loads((DATA / "meta.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        meta = {"updated": {}, "yahoo": {}}  # FRED의 마지막 갱신 시각, Yahoo로 앞부분을 채운 시리즈
    data, updated, errors = {}, {}, {}

    def one(s):
        try:
            data[s], updated[s] = fetch(s, key, meta["updated"])
        except Exception as e:
            errors[s] = str(e)
            if rows := load_rows(s):  # 이 시리즈만 마지막으로 저장한 값을 쓴다
                data[s], updated[s] = rows, (meta["updated"].get(s) or "")[:10] or None

    cn = {}  # 중국은 기관마다 줄을 세워 받는다. 느려도 FRED 자리를 차지하지 않게 따로 돌린다
    for s in ids:
        if s in china.SERIES:
            cn.setdefault(china.SERIES[s][0], []).append(s)
    with ThreadPoolExecutor(8) as pool, ThreadPoolExecutor(len(cn) or 1) as pool2:
        slow = [pool2.submit(lambda names: [one(s) for s in names], names) for names in cn.values()]
        issuance = pool.submit(treasury.collect, sys.modules[__name__])
        list(pool.map(one, [s for s in ids if s not in china.SERIES]))
        [f.result() for f in slow]
    ecos_again(errors, one)
    tdata, tupdated, terrors, extra, panel = issuance.result()
    data.update(tdata)
    updated.update(tupdated)
    errors.update(terrors)
    write("data/meta.json", json.dumps(meta, indent=0, sort_keys=True) + "\n")
    heavy = [s for s in errors if s not in china.SERIES]  # 중국 기관이 끊겨도 다른 나라 갱신은 막지 않는다. 카드에만 '미확인'으로 보인다
    if len(heavy) > len(ids) * MAX_FAIL:
        s = heavy[0]
        raise RuntimeError(f"{len(ids)}개 중 {len(heavy)}개 수신 실패 (예: {s} {errors[s]})")

    sections, missing = [], []
    for title, code, groups in layout:
        out = []
        for gname, specs in groups:
            cards = []
            for spec in specs:
                legs = getattr(spec[1], "legs", {})
                bad = {i: errors[i] for i in spec[1].ids if i in errors}
                nokey = bad and all("가 없습니다" in e for e in bad.values())  # 키를 아직 넣지 않은 지표는 카드에만 표시한다
                why = "갱신 멈춤" if nokey else (("·".join(legs[i] for i in bad) + " ") if legs else "") + "갱신 실패" if bad else ""
                try:
                    cards.append(card(spec, data, updated, code, meta["yahoo"]) | {k: v for k, v in extra.get(spec[1].ids[0], {}).items() if v})
                    if spec[0] in NEW:
                        cards[-1]["new"] = True
                    if spec[0] in SUB:
                        cards[-1]["sub"] = SUB[spec[0]]
                    if spec[0] in SWITCHED:
                        cards[-1]["sw"] = SWITCHED[spec[0]]
                    if spec[0] == "엔·달러":
                        cards[-1]["how"] = "계산값: (1유로당 엔) ÷ (1유로당 달러)"
                    if legs:
                        cards[-1]["day"] = "기준일 " + cards[-1]["date"]
                    if pc_only(spec[1].ids):
                        cards[-1]["how"] += ". 재배포 금지 자료라 이 PC의 화면에서만 보인다"
                    if bad:
                        cards[-1]["err"] = why
                        if nokey:
                            cards[-1]["stop"] = True
                        else:
                            missing.append(f"{title} {spec[0]}")
                except Exception as e:
                    if bad or legs:  # 저장된 값도 없으면 값 없이 '미확인'과 이유만 보인다
                        i = next(iter(bad or spec[1].ids))
                        cards.append({"name": spec[0], "pending": True, "unit": spec[2], "src": source(spec[1].ids), "code": code or COUNTRY.get(i),
                                      "url": EXT[i][2] if i in EXT else "https://ecos.bok.or.kr/" if i in KR else "https://fred.stlouisfed.org/series/" + i, "why": why or "같은 날짜의 두 금리가 없음"})
                        if nokey:
                            continue
                    missing.append(f"{title} {spec[0]}")
                    log(f"계산 실패: {spec[0]}: {type(e).__name__} {e}")
            if cards:
                out.append({"name": gname, "cards": cards} | ({"panel": panel} if panel and gname == "미 재무부 국채발행" else {}))
        sections.append({"name": title, "code": code, "groups": out})
    for s, e in errors.items():
        log(f"일부 실패: {s}: {e}")
    specs = {c[1].key: (c[0], c[1], c[2], c[3]) for _, _, gs in reversed(layout) for _, cs in gs for c in cs if c[1]}
    try:
        analysis = signals.build(data, now.date(), specs)
    except Exception as e:
        log(f"규칙 분석 실패: {type(e).__name__} {e}")
        analysis = None
        missing.append("시장상황·지표분석·과거비교")
    return {"analysis": analysis, "updated": now.strftime("%Y-%m-%d %H:%M"), "ts": int(now.timestamp() * 1000), "recentDays": RECENT_DAYS,
            "missing": missing, "sections": sections}


MARKET = set("""SP500 NASDAQCOM DJIA NIKKEI225 VIXCLS DTWEXBGS FXKRW FXJPY FXEUR DEXCHUS DCOILWTICO DCOILBRENTEU TSYTGA TSYGAP TSYSCHED
DHHNGSP DGS30 DGS10 DGS2 T10Y2Y T10Y3M T10YIE DFII10 BAMLC0A0CM BAMLC0A0CMEY BAA10Y BAMLH0A0HYM2 BAMLH0A0HYM2EY
CBBTCUSD CBETHUSD KOSPI KOSDAQ KTB2Y KTB10Y KRCORPAA KRCORPBBB JGB2Y DE2Y FR2Y JGB10Y DE10Y FR10Y CN2Y CN10Y""".split())  # 시세형(시세일·전일 대비). 나머지는 발표형(발표일·직전 대비)
DAILY = set("""SP500 NASDAQCOM DJIA NIKKEI225 VIXCLS DTWEXBGS FXKRW FXJPY FXEUR DEXCHUS DCOILWTICO DCOILBRENTEU
DHHNGSP DFF SOFR DGS30 DGS10 DGS2 T10Y2Y T10Y3M T10YIE DFII10 THREEFYTP10 BAMLC0A0CM BAMLC0A0CMEY BAA10Y BAMLH0A0HYM2
BAMLH0A0HYM2EY RRPONTSYD CBBTCUSD CBETHUSD KOSPI KOSDAQ BOKRATE KTB2Y KTB10Y KRCORPAA KRCORPBBB JGB2Y DE2Y FR2Y JGB10Y DE10Y FR10Y CN2Y CN10Y CNLPR1Y JPPOLICY""".split())  # 짧게 받아도 되는 일별 시리즈


# ---------- 출력 ----------
def ai_results():
    """data/ai.json: 범위별 마지막 AI 분석. ai.py가 만든다."""
    try:
        return json.loads((DATA / "ai.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


# 요금과 잔액은 공개하지 않는다. 저장소(state 브랜치)에는 암호화한 ai_usage.enc만 올라가고 화면에는 이 PC의 data/cost.local.js로만 보인다.
def _stream(key, nonce, n):
    return b"".join(hmac.digest(key, b"enc" + nonce + i.to_bytes(8, "big"), "sha256") for i in range(n // 32 + 1))[:n]


def seal(text, key):
    raw, nonce, key = text.encode(), os.urandom(16), hashlib.sha256(key.encode()).digest()
    body = nonce + bytes(a ^ b for a, b in zip(raw, _stream(key, nonce, len(raw))))
    return base64.b64encode(body + hmac.digest(key, b"mac" + body, "sha256")).decode()


def unseal(blob, key):
    raw, key = base64.b64decode(blob), hashlib.sha256(key.encode()).digest()
    body, mac = raw[:-32], raw[-32:]
    if not hmac.compare_digest(mac, hmac.digest(key, b"mac" + body, "sha256")):
        raise RuntimeError("요금 기록을 읽지 못했습니다 (AI_COST_KEY 확인)")
    return bytes(a ^ b for a, b in zip(body[16:], _stream(key, body[:16], len(body) - 16))).decode()


def on_actions():
    return bool(os.environ.get("GITHUB_ACTIONS"))


def ai_budget():
    text = os.environ.get("AI_BUDGET", "") if on_actions() else (ROOT / "ai_budget.json").read_text(encoding="utf-8")
    if not text:
        raise RuntimeError("AI_BUDGET Secret이 없습니다")
    return json.loads(text)


USAGE = "time,scope,model,input,output,usd"
WEB_USAGE = "https://raw.githubusercontent.com/servetech67-gif/macro-dashboard/state/ai_usage.enc"


WEB_AI = WEB_USAGE.replace("ai_usage.enc", "ai.enc")


def web_ai():
    """웹(Actions)이 만든 AI 분석을 이 PC로 가져온다. PC는 분석을 만들지 않는다. 범위마다 나중에 만든 것을 쓴다. 바뀌었으면 True"""
    if on_actions():
        return False
    try:
        web, here = json.loads(unseal(get(WEB_AI).decode("ascii"), load_key("AI_COST_KEY"))), ai_results()
    except Exception as e:
        log(f"웹의 AI 분석을 받지 못함: {e if isinstance(e, RuntimeError) else type(e).__name__}")
        return False
    new = here | {k: a for k, a in web.items() if a.get("time", "") >= here.get(k, {}).get("time", "")}
    if new == here:
        return False
    write("data/ai.json", json.dumps(new, ensure_ascii=False, indent=0) + "\n")
    log("웹의 AI 분석 반영")
    return True


def ai_usage():
    """요금 기록의 줄 목록. 웹에서는 암호화한 파일을, PC에서는 PC 기록과 받아 둔 웹 기록을 합쳐 읽는다."""
    if on_actions():  # 기록이 없거나 못 읽으면 잔액과 하루 한도를 지킬 수 없으므로 멈춘다
        try:
            blob = (DATA / "ai_usage.enc").read_text(encoding="ascii")
        except FileNotFoundError:
            raise RuntimeError("요금 기록(data/ai_usage.enc)이 없습니다") from None
        return unseal(blob, load_key("AI_COST_KEY")).splitlines()[1:]
    here = (DATA / "ai_usage.csv").read_text(encoding="utf-8").splitlines()[1:] if (DATA / "ai_usage.csv").exists() else []
    web = DATA / "ai_usage.local.enc"
    if web.exists():
        here = sorted((Counter(here) | Counter(unseal(web.read_text(encoding="ascii"), load_key("AI_COST_KEY")).splitlines()[1:])).elements())
    return here


def ai_usage_add(lines):
    text = "\n".join([USAGE, *(ai_usage() if on_actions() else (DATA / "ai_usage.csv").read_text(encoding="utf-8").splitlines()[1:] if (DATA / "ai_usage.csv").exists() else []), *lines]) + "\n"
    write("data/ai_usage.enc", seal(text, load_key("AI_COST_KEY"))) if on_actions() else write("data/ai_usage.csv", text)


def ai_cost(now):
    """예상 요금(달러): 오늘, 이번 달, 잔액"""
    rows = [(x.split(",")[0], float(x.split(",")[5] or 0)) for x in ai_usage()]

    def total(prefix):
        return sum(v for t, v in rows if t.startswith(prefix))
    return {"month": now.month, "today": total(f"{now:%Y-%m-%d}"), "used": total(f"{now:%Y-%m}"), "left": ai_budget()["charged"] - total("")}


def local_cost(refresh=False):
    """이 PC의 화면에만 보일 요금 파일을 만든다. refresh면 웹의 암호화된 기록을 먼저 받는다."""
    if on_actions():
        return
    try:
        if refresh:
            try:
                key = load_key("AI_COST_KEY")
            except RuntimeError:
                key = None  # 배포 전에는 키가 없다
            if key:
                blob = get(WEB_USAGE).decode("ascii")
                unseal(blob, key)
                write("data/ai_usage.local.enc", blob)
    except Exception as e:
        log(f"웹의 요금 기록을 받지 못함: {e}")
    try:
        c = ai_cost(datetime.now(KST))
        write("data/cost.local.js", f"window.mmCost={json.dumps({'used': round(c['used'], 4), 'left': round(c['left'], 4)})}\n")
    except Exception as e:
        log(f"요금 표시 실패: {e}")


def render(payload):
    import ai  # 예정 시각표. ai.py가 이 파일을 쓰므로 여기서 불러온다
    payload = {k: v for k, v in payload.items() if k != "aiCost"} | {"ai": ai_results(), "aiDue": ai.due_times(datetime.now(KST))}
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    # 국기는 flags/*.svg를 문서 안에 넣는다. 앱이 저장해 둔 HTML 사본만으로도 보인다.
    flags = {k: "data:image/svg+xml," + urllib.parse.quote((ROOT / "flags" / f"{k.lower()}.svg").read_text(encoding="utf-8"))
             for k in ("US", "KR", "JP", "EU", "CN")}
    return (ROOT / "template.html").read_text(encoding="utf-8").replace("__FLAGS__", json.dumps(flags)).replace("__DATA__", blob)


def previous():
    try:
        old = (ROOT / "index.html").read_text(encoding="utf-8")
        return json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', old, re.S).group(1))
    except (OSError, AttributeError, ValueError):
        return None


def write(name, text):
    tmp = ROOT / f"{name}.tmp"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, ROOT / name)


def log(msg):
    line = f"{datetime.now(KST):%Y-%m-%d %H:%M:%S} {msg}"
    if sys.stdout:  # pythonw에는 표준 출력이 없다
        print(line)
    if not os.environ.get("GITHUB_ACTIONS"):
        with open(ROOT / "update.log", "a", encoding="utf-8") as fp:
            fp.write(line + "\n")


def main():
    if "--ai" in sys.argv:  # 지표는 받지 않고 웹의 AI 분석과 요금만 가져온다
        new = web_ai()
        local_cost(refresh=True)
        if new and (old := previous()) and "sections" in old:
            write("index.html", render(old))
        return 0
    now, old = datetime.now(KST), previous()
    local_cost(refresh="--manual" not in sys.argv)
    if "--manual" not in sys.argv:
        web_ai()
    local_manual()
    if "--manual" in sys.argv:  # FRED는 받지 않고 직접 입력한 값만 다시 넣는다
        if not old or "sections" not in old:
            log("실패: 저장된 자료가 없습니다. python update.py를 먼저 실행하세요.")
            return 1
        write("index.html", render(old))
        log("직접 입력 값 반영")
        return 0
    try:
        payload = build(load_key(), now)
        html = render(payload)
    except Exception as e:
        log(f"실패: {e}")
        if old and "sections" in old:  # 마지막 정상 자료에 실패 표시만 붙인다
            write("index.html", render(old | {"failed": now.isoformat(timespec="seconds")}))
        return 1
    write("index.html", html)
    write("status.json", json.dumps({"updated": now.isoformat(timespec="seconds")}) + "\n")
    n = sum(not c.get("pending") for s in payload["sections"] for g in s["groups"] for c in g["cards"])
    log(f"완료: {n}개 지표, 받지 못함 {len(payload['missing'])}개 {payload['missing'] or ''}")
    return 0


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
