"""에뮬레이터에서 실제 앱의 버튼을 눌러 창이 열리고 닫히는지 본다. 결과에는 지표 값을 적지 않는다.

python3 ui_test.py <사진 폴더>    사진은 smoke.sh가 WEB_PASSWORD로 잠근 뒤에만 밖으로 나간다
"""
import re
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

import live_test

PKG = "com.servetech.macromonitor"
SHOTS = Path(sys.argv[1])
SIZES = [("phone", 1080, 2400, 420), ("fold", 1812, 2176, 420)]  # 일반 폰, 폴드 펼친 화면
PAGE = (11, 20, 36)  # template.html의 바탕색
bad = 0


def adb(*a):
    return subprocess.run(["adb", *a], capture_output=True, timeout=60).stdout


def nodes():
    """화면에 실제로 보이는 (글, 종류, 왼쪽, 위, 오른쪽, 아래)"""
    adb("shell", "rm", "-f", "/sdcard/u.xml")
    adb("shell", "uiautomator", "dump", "/sdcard/u.xml")
    out = []
    for n in re.findall(r"<node [^>]*>", adb("exec-out", "cat", "/sdcard/u.xml").decode("utf-8", "replace")):
        at = dict(re.findall(r'([\w-]+)="([^"]*)"', n))
        x0, y0, x1, y1 = map(int, re.findall(r"\d+", at.get("bounds", "0 0 0 0"))[:4])
        if at.get("package") == PKG and x1 > x0 and y1 > y0:
            out.append((at.get("text") or at.get("content-desc") or "", at.get("class", "").rsplit(".", 1)[-1], x0, y0, x1, y1))
    return out


def find(test, sec=20):
    end = time.time() + sec
    while True:
        hit = [n for n in nodes() if test(n)]
        if hit or time.time() > end:
            return hit[0] if hit else None


def tap(n):
    adb("shell", "input", "tap", str((n[2] + n[4]) // 2), str((n[3] + n[5]) // 2))


def report(ok, what):
    global bad
    bad += not ok
    print(("통과: " if ok else "실패: ") + what, flush=True)
    return ok


def text(*words):
    return lambda n: any(w in n[0] for w in words)


closer = text("닫기")
fab = lambda n: n[0] == "AI분석"


def tall(name):
    """사진에서 창의 높이(dp). 창 왼쪽 여백의 세로줄에서 어두워지지 않은 바탕색만 센다. 접힌 창은 화면 구조에는 남아 있어도 사진에서는 0에 가깝다"""
    im = Image.open(SHOTS / f"{size}_{name}.png").convert("RGB")
    x = int((8 if name == "ai" else 25) * dpi / 160)
    return sum(max(abs(a - b) for a, b in zip(im.getpixel((x, y)), PAGE)) <= 6 for y in range(im.height)) / (dpi / 160)


def opened(name, what, need, least):
    ok = find(closer, 15) and find(text(need), 10)
    time.sleep(1.5)
    (SHOTS / f"{size}_{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))
    return report(bool(ok) and tall(name) >= least, f"[{size}] {what} 열림 (창 높이 {tall(name):.0f}dp)")


def front():
    """지금 앞에 있는 앱이 우리 앱인가"""
    return any("topResumedActivity" in x and PKG in x for x in adb("shell", "dumpsys", "activity", "activities").decode().splitlines())


def back(what):
    adb("shell", "input", "keyevent", "BACK")
    time.sleep(1)
    report(front() and bool(find(fab, 10)) and not find(closer, 0), f"[{size}] {what}: 뒤로 가기로 창만 닫힘")


def on_top(name):
    return any("topResumedActivity" in x and PKG + "/." + name in x for x in adb("shell", "dumpsys", "activity", "activities").decode().splitlines())


def wait_top(name, sec=15):
    end = time.time() + sec
    while not on_top(name) and time.time() < end:
        time.sleep(1)
    return on_top(name)


def live():
    """실시간 창: 버튼으로 열기, 분리 확인, 뒤로 가기(기기 버튼과 화면의 "뒤로")"""
    for way in ("기기 뒤로 가기", "화면의 뒤로"):
        home()
        n = find(lambda n: n[0] == "실시간")
        if not n:
            return report(False, f"[{size}] 실시간 버튼을 찾지 못함")
        tap(n)
        if not report(wait_top("LiveActivity"), f"[{size}] 실시간 버튼으로 창 열림"):
            return
        try:
            if way == "기기 뒤로 가기":
                live_test.isolated(report, size)
                (SHOTS / f"{size}_live.png").write_bytes(adb("exec-out", "screencap", "-p"))
                adb("shell", "input", "keyevent", "BACK")
            else:
                live_test.press_back_link()
        except Exception as e:  # 값이 섞일 수 있어 종류만 적는다
            report(False, f"[{size}] 실시간 창 시험 중단: {type(e).__name__} {e if isinstance(e, RuntimeError) else ''}")
            adb("shell", "input", "keyevent", "BACK")
        report(wait_top("MainActivity") and bool(find(fab, 10)) and not find(closer, 0), f"[{size}] {way}: 원래 화면으로 돌아옴")


def home():
    """창이 남아 있으면 앱을 다시 띄워 첫 화면에서 시작한다"""
    if find(fab, 0) and not find(closer, 0):
        return
    adb("shell", "am", "force-stop", PKG)
    adb("shell", "am", "start", "-W", "-n", PKG + "/.MainActivity")
    find(fab, 60)
    time.sleep(2)


def card():
    """화면 아래쪽에 보이는 카드 하나"""
    skip = ("AI분석", "알림", "새로고침", "종", "보기", "목록")
    return find(lambda n: n[1] == "Button" and n[0] and n[3] > high * .3 and n[5] < high * .85 and n[4] - n[2] > 40 and not any(w in n[0] for w in skip))


def title():
    find(lambda n: n[0] == "거시경제 모니터링")
    high = min((n[5] - n[3] for n in nodes() if n[0] == "거시경제 모니터링"), default=9999) / (dpi / 160)  # 페이지 전체도 같은 이름이라 가장 작은 것
    report(high < 42, f"[{size}] 제목 한 줄 (높이 {high:.0f}dp)")


for size, wide, high, dpi in SIZES:
    adb("shell", "wm", "size", f"{wide}x{high}")
    adb("shell", "wm", "density", str(dpi))
    time.sleep(3)
    adb("shell", "am", "force-stop", PKG)
    home()
    (SHOTS / f"{size}_main.png").write_bytes(adb("exec-out", "screencap", "-p"))
    title()
    live()
    for name, what, first, then, need, least in (
            ("detail", "카드 상세", card, None, "지표간 비교", 500),
            ("compare", "지표간 비교", card, "지표간 비교", "지표 선택", 500),
            ("pick", "AI분석 범위 고르기", lambda: find(fab), None, "분석 범위", 300),
            ("ai", "AI분석", lambda: find(fab), "미국", "AI 분석", 500),
            ("alarm", "알림", lambda: find(lambda n: n[0].startswith("알림") and n[1] == "Button"), None, "종을 켠", 100)):
        home()
        n = first()
        if not n:
            report(False, f"[{size}] {what}: 누를 곳을 찾지 못함")
            continue
        tap(n)
        if then:
            time.sleep(1.5)
            n = find(lambda n: (then in n[0]) and n[1] == "Button" and n[3] > 0, 10)
            if not n:
                (SHOTS / f"{size}_{name}.png").write_bytes(adb("exec-out", "screencap", "-p"))
                report(False, f"[{size}] {what}: 앞 창에서 {then} 버튼이 보이지 않음")
                continue
            tap(n)
            time.sleep(1.5)
        if opened(name, what, need, least):
            back(what)
    home()
    adb("shell", "input", "keyevent", "BACK")
    time.sleep(2)
    crash = "Process: " + PKG in adb("logcat", "-d", "-s", "AndroidRuntime:E").decode("utf-8", "replace")
    report(not front() and not crash, f"[{size}] 창이 없을 때 뒤로 가기: 앱에서 나감 (앞에 있음 {front()}, 충돌 {crash})")

size, wide, high, dpi = SIZES[0]
adb("shell", "wm", "size", f"{wide}x{high}")
adb("shell", "settings", "put", "system", "font_scale", "1.3")
time.sleep(3)
adb("shell", "am", "force-stop", PKG)
home()
size = "phone 큰 글씨"
title()
(SHOTS / "phone_font.png").write_bytes(adb("exec-out", "screencap", "-p"))
adb("shell", "settings", "put", "system", "font_scale", "1.0")
for what in ("size", "density"):
    adb("shell", "wm", what, "reset")
sys.exit(1 if bad else 0)
