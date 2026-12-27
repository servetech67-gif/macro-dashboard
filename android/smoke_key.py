"""에뮬레이터 시험용: WEB_PASSWORD와 웹의 salt로 만든 키를 앱 설정 파일 모양으로 적는다."""
import base64
import hashlib
import os
import re
import unicodedata
import urllib.request

page = urllib.request.urlopen(os.environ.get("PAGE", "https://servetech67-gif.github.io/macro-dashboard/")).read().decode()
salt, rounds = re.search(r"salt=un\('([^']+)'\)", page)[1], int(re.search(r"iterations:(\d+)", page)[1])
word = unicodedata.normalize("NFC", os.environ["WEB_PASSWORD"]).strip().encode()
key = base64.b64encode(hashlib.pbkdf2_hmac("sha256", word, base64.b64decode(salt), rounds)).decode()
print("<?xml version='1.0' encoding='utf-8' standalone='yes' ?>")
print(f'<map>\n    <string name="key">{key}</string>\n</map>')
