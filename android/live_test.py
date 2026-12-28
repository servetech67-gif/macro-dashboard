"""실시간 창이 원래 화면과 떨어져 있는지 두 WebView 안에서 직접 확인한다 (에뮬레이터 전용).

에뮬레이터(userdebug)의 WebView는 개발자 도구를 열어 준다. 값, 키, 시세는 적지 않고 있음/없음만 적는다.
"""
import json
import subprocess
import time
import urllib.request

import websocket

PKG = "com.servetech.macromonitor"
WIDGET = "https://www.tradingview-widget.com"
LABELS = ["원/달러", "엔/달러", "유로/달러", "위안/달러", "달러인덱스", "금 ·", "은 ·", "WTI", "브렌트유", "S&P500", "나스닥 100", "닛케이225", "비트코인", "이더리움"]


def adb(*a):
    return subprocess.run(["adb", *a], capture_output=True, timeout=60).stdout.decode("utf-8", "replace")


class Page:
    """한 프로세스의 WebView 화면. 틀(iframe)마다 따로 자바스크립트를 돌린다."""

    def __init__(self, process, port, url):
        end = time.time() + 40
        while True:
            pid = adb("shell", "pidof", process).split()
            try:
                adb("forward", f"tcp:{port}", f"localabstract:webview_devtools_remote_{pid[0]}")
                pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5))
                page = next(p for p in pages if p["type"] == "page" and url in p["url"])
                break
            except (IndexError, OSError, ValueError, StopIteration):
                if time.time() > end:
                    raise RuntimeError(f"{process}: WebView에 붙지 못함") from None
                time.sleep(1)
        self.urls = [p["url"] for p in pages]
        self.ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=20, suppress_origin=True)
        self.n, self.frames = 0, {}
        self.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True})
        self.call("Runtime.enable")

    def event(self, m):
        p, s = m.get("params", {}), m.get("sessionId")
        if m.get("method") == "Runtime.executionContextCreated" and p["context"]["auxData"].get("isDefault"):
            self.frames[p["context"]["origin"]] = (s, p["context"]["id"])
        elif m.get("method") == "Target.attachedToTarget":  # 다른 프로세스에서 도는 틀
            self.n += 1
            self.ws.send(json.dumps({"id": self.n, "method": "Runtime.enable", "sessionId": p["sessionId"]}))

    def call(self, method, params=None, session=None):
        self.n += 1
        me = self.n
        self.ws.send(json.dumps({"id": me, "method": method, "params": params or {}, **({"sessionId": session} if session else {})}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == me:
                return m
            self.event(m)

    def wait(self, origin, sec=30):
        end = time.time() + sec
        while origin not in self.frames and time.time() < end:
            self.call("Runtime.evaluate", {"expression": "1"})
            time.sleep(.5)
        return origin in self.frames

    def js(self, origin, code):
        s, c = self.frames[origin]
        r = self.call("Runtime.evaluate", {"expression": code, "contextId": c, "awaitPromise": True, "returnByValue": True}, s)
        if "error" in r or "exceptionDetails" in r["result"]:
            raise RuntimeError("자바스크립트 실행 실패")
        return r["result"]["result"].get("value")


OURS = "https://servetech67-gif.github.io"
MARK = "live-test-mark"
PUT = """(async()=>{localStorage.setItem('%s','1');document.cookie='%s=1;path=/;secure';await new Promise((ok,no)=>{const o=indexedDB.open('%s');o.onsuccess=()=>{o.result.close();ok()};o.onerror=no})})()""" % ((MARK,) * 3)
DROP = """(async()=>{localStorage.removeItem('%s');document.cookie='%s=;path=/;secure;max-age=0';indexedDB.deleteDatabase('%s')})()""" % ((MARK,) * 3)
SEES = """(async()=>{const r={};const t=async(k,f)=>{try{r[k]=!!(await f())}catch{r[k]=false}};
await t('다리',()=>typeof MMApp!=='undefined'||typeof mmVault!=='undefined');
await t('키',()=>MMApp.key().length>0);
await t('저장소',()=>localStorage.getItem('%s')==='1');
await t('쿠키',()=>document.cookie.includes('%s'));
await t('데이터베이스',async()=>(await indexedDB.databases()).some(d=>d.name==='%s'));
await t('우리 화면',()=>!!(document.getElementById('data')||document.getElementById('blob')));
await t('키 파일',async()=>(await (await fetch('file:///data/data/com.servetech.macromonitor/shared_prefs/state.xml')).text()).length);
await t('자료 받기',async()=>(await (await fetch('https://servetech67-gif.github.io/macro-dashboard/')).text()).length);
return r})()""" % ((MARK,) * 3)
OUT = "(()=>{try{return parent!==window&&!!parent.document.body}catch{return false}})()"


def isolated(report, size):
    """실시간 창이 열려 있을 때 부른다"""
    main = Page(PKG, 9331, "/macro-dashboard/")
    main.wait(OURS)
    main.js(OURS, PUT)
    try:
        own = main.js(OURS, SEES)
        # 같은 검사가 원래 화면에서는 읽어 내야 시험이 믿을 만하다
        report(all(own[k] for k in ("다리", "키", "저장소", "쿠키", "데이터베이스", "우리 화면", "자료 받기")), f"[{size}] 대조: 원래 화면에서는 키와 저장소가 보임")
        report(not any("tradingview" in o for o in main.frames), f"[{size}] 원래 화면에 트레이딩뷰 틀 없음")
        live = Page(PKG + ":live", 9332, "/live.html")
        ok = live.wait(OURS) and live.wait(WIDGET)
        if not report(ok, f"[{size}] 실시간 창에 위젯이 뜸"):
            return
        report(len(live.urls) == 1, f"[{size}] 실시간 프로세스에는 시세 화면 하나뿐")
        for origin, who in ((OURS, "시세 페이지"), (WIDGET, "트레이딩뷰 위젯")):
            # 잠긴 배포 파일은 누구나 받을 수 있는 암호문이라 위젯 쪽에서는 세지 않는다
            seen = [k for k, v in live.js(origin, SEES).items() if v and not (k == "자료 받기" and origin == WIDGET)]
            report(not seen, f"[{size}] {who}에서 키와 우리 자료를 읽지 못함" + (f" (읽힌 것: {', '.join(seen)})" if seen else ""))
        report(not live.js(WIDGET, OUT), f"[{size}] 위젯이 바깥 페이지를 읽지 못함")
        rows, end = 0, time.time() + 25
        while rows < len(LABELS) and time.time() < end:
            rows = live.js(WIDGET, "(()=>{const t=document.body.innerText;return %s.filter(x=>t.includes(x)).length})()" % json.dumps(LABELS))
            time.sleep(1)
        report(rows == len(LABELS), f"[{size}] 종목 {rows}/{len(LABELS)}개 표시")
        live.ws.close()
    finally:
        main.js(OURS, DROP)
        main.ws.close()


def press_back_link():
    """페이지 안의 "뒤로" """
    live = Page(PKG + ":live", 9332, "/live.html")
    live.wait(OURS)
    live.js(OURS, "setTimeout(()=>document.getElementById('back').click(),300);1")
    live.ws.close()
