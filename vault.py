"""웹과 저장소에 올릴 파일을 비밀번호로 암호화한다. cryptography 패키지가 필요하다. PC에서 매일 돌리는 update.py는 이 파일을 쓰지 않는다.

python vault.py open     state/state.bin -> data/, index.html, status.json   (GitHub Actions: 갱신 전)
python vault.py close    data/, index.html, status.json -> state/state.bin, site/   (GitHub Actions: 갱신 후)

비밀번호는 WEB_PASSWORD(환경변수 또는 .env)에서만 읽는다. 키 = PBKDF2-SHA256(비밀번호, salt), 암호 = AES-256-GCM.
봉투 = nonce 12바이트 + 암호문. 용도(aad)가 다르면 열리지 않으므로 파일을 서로 바꿔치기할 수 없다.
"""
import base64
import gzip
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sys
import tarfile
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import update as u

ROUNDS = 600_000
MIN_LENGTH = 12  # 암호문은 누구나 받아 갈 수 있어 짧은 비밀번호는 대입으로 풀린다
MAGIC = b"MMV1"
STATE, SITE = u.ROOT / "state", u.ROOT / "site"
KEEP = ("index.html", "status.json")


def password():
    text = unicodedata.normalize("NFC", u.load_key("WEB_PASSWORD")).strip()
    if len(text) < MIN_LENGTH:
        raise RuntimeError(f"WEB_PASSWORD가 {MIN_LENGTH}자보다 짧습니다")
    return text.encode()


def derive(salt):
    return hashlib.pbkdf2_hmac("sha256", password(), salt, ROUNDS)


def box(key, raw, use):
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, gzip.compress(raw, 9, mtime=0), use.encode())


def unbox(key, blob, use):
    try:
        return gzip.decompress(AESGCM(key).decrypt(blob[:12], blob[12:], use.encode()))
    except InvalidTag:
        raise RuntimeError("암호화된 자료를 열지 못했습니다 (WEB_PASSWORD가 자료를 잠근 비밀번호와 다름)") from None


def salt_now():
    """salt가 바뀌면 기억해 둔 키가 모두 쓸모없어지므로 처음 정한 것을 계속 쓴다. 비밀번호를 바꿀 때는 PC에서 state/를 지우고 다시 만든다."""
    try:
        head = (STATE / "state.bin").read_bytes()[:20]
    except FileNotFoundError:
        return os.urandom(16)
    if head[:4] != MAGIC:
        raise RuntimeError("state.bin 형식이 다릅니다")
    return head[4:]


def private(path):
    """묶음에 넣지 않을 파일: 이 PC에서만 보는 값, 따로 잠근 요금 기록, 다시 만들 수 있는 것"""
    return ".local." in path.name or path.name.startswith("ai_usage") or path.suffix == ".tmp" or u.pc_only(re.split(r"[^0-9A-Za-z]+", path.name))


def public(html):
    """이 PC에서만 보는 카드(재배포 금지 자료)를 뺀 화면. 갱신이 실패해 옛 화면을 다시 쓸 때도 새지 않게 잠그기 직전에 거른다."""
    m = re.search(r'(<script id="data" type="application/json">)(.*?)(</script>)', html, re.S)
    data = json.loads(m[2])
    for s in data["sections"]:
        for g in s["groups"]:
            g["cards"] = [c for c in g["cards"] if not u.pc_only(c.get("ids"))]
    return html[:m.start(2)] + json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c") + html[m.end(2):]


def open_state():
    raw = (STATE / "state.bin").read_bytes()
    pack = unbox(derive(salt_now()), raw[20:], "state")
    with tarfile.open(fileobj=io.BytesIO(pack)) as tar:
        tar.extractall(u.ROOT, filter="data")
    if (STATE / "ai_usage.enc").exists():
        shutil.copy(STATE / "ai_usage.enc", u.DATA / "ai_usage.enc")


def close():
    salt = salt_now()
    key = derive(salt)
    if (STATE / "state.bin").exists():
        unbox(key, (STATE / "state.bin").read_bytes()[20:], "state")  # 비밀번호가 어긋난 채 덮어쓰지 않는다
    html = public((u.ROOT / "index.html").read_text(encoding="utf-8"))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for p in [u.ROOT / n for n in KEEP] + sorted(u.DATA.rglob("*")):
            if p.name == "index.html":
                raw = html.encode()
                info = tarfile.TarInfo("index.html")
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
            elif p.is_file() and not private(p):
                tar.add(p, p.relative_to(u.ROOT).as_posix())
    shutil.rmtree(SITE, ignore_errors=True)
    (SITE / "v").mkdir(parents=True)

    def name(m):
        """과거 자료: 파일 이름에도 지표 이름이 드러나지 않게 한다."""
        new = f"v/{hmac.digest(key, m[1].encode(), 'sha256')[:12].hex()}.bin"
        (SITE / new).write_bytes(box(key, (u.ROOT / m[1]).read_bytes(), "view"))
        return f'"more":"{new}"'
    page = re.sub(r'"more":"(data/view/[^"]+)"', name, html)
    b64 = lambda raw: base64.b64encode(raw).decode()
    lock = (u.ROOT / "lock.html").read_text(encoding="utf-8")
    for a, b in (("__SALT__", b64(salt)), ("__ROUNDS__", str(ROUNDS)), ("__BLOB__", b64(box(key, page.encode(), "page")))):
        lock = lock.replace(a, b)
    (SITE / "index.html").write_text(lock, encoding="utf-8", newline="\n")
    # 갱신 시각만 잠그지 않는다. 앱이 비밀번호 없이도 갱신 지연을 알 수 있다
    updated = json.loads((u.ROOT / "status.json").read_text(encoding="utf-8"))["updated"]
    (SITE / "status.json").write_text(json.dumps({"updated": updated}) + "\n", encoding="utf-8", newline="\n")
    shutil.copy(u.ROOT / "live.html", SITE / "live.html")  # 트레이딩뷰 위젯만 있는 공개 화면. 잠그지 않는다
    STATE.mkdir(exist_ok=True)
    (STATE / "state.bin").write_bytes(MAGIC + salt + box(key, buf.getvalue(), "state"))
    if (u.DATA / "ai_usage.enc").exists():
        shutil.copy(u.DATA / "ai_usage.enc", STATE / "ai_usage.enc")
    # PC가 가져갈 AI 분석. PC에는 cryptography가 없어 요금 기록과 같은 방식으로 잠근다
    (STATE / "ai.enc").write_text(u.seal(json.dumps(u.ai_results(), ensure_ascii=False), u.load_key("AI_COST_KEY")), encoding="ascii")
    check(key, page)


def check(key, page):
    """올리기 직전 확인: 정해진 파일만 있고, 잠금 화면이 다시 열리며, 원본이 남아 있지 않다."""
    extra = [p for d in (SITE, STATE) for p in d.rglob("*") if p.is_file() and not re.fullmatch(r"site/(index\.html|live\.html|status\.json|v/[0-9a-f]{24}\.bin)|state/(state\.bin|ai_usage\.enc|ai\.enc)", p.relative_to(u.ROOT).as_posix())]
    shell = (SITE / "index.html").read_text(encoding="utf-8")
    blob = re.search(r'<script id="blob" type="text/plain">([^<]+)</script>', shell)
    if extra or not blob or unbox(key, base64.b64decode(blob[1]), "page") != page.encode() or '"sections"' in shell:
        raise RuntimeError("암호화 결과가 예상과 다릅니다. 올리지 않습니다")


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        {"open": open_state, "close": close}[sys.argv[1]]()
        print("완료:", sys.argv[1])
    except (RuntimeError, OSError) as e:
        print(f"::error::{e}" if u.on_actions() else f"실패: {e}")
        sys.exit(1)
