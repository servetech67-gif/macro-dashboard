# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

사용자는 금융 전문가다. 한국어 존댓말로 짧게 답하고 용어를 풀어 설명하지 않는다.

## 공개 저장소다. 원본을 올리지 않는다

웹과 앱은 사용자와 친구만 본다. 저장소, Actions 로그, 아티팩트는 누구나 볼 수 있다.

- `main`에는 코드만 둔다. 자료(`data/`), 화면(`index.html`), `status.json`은 `.gitignore`에 있다.
- 자료는 `vault.py`가 `WEB_PASSWORD`로 잠가 `state` 브랜치에 커밋 하나로만 둔다(매번 강제로 덮어쓴다). 웹에는 `site/`만 배포한다.
- `WEB_PASSWORD`, API 키, 요금은 채팅·코드·로그·이슈에 적지 않는다. `.env`와 GitHub Secrets에만 둔다.
- Actions에서 도는 코드는 지표 값이나 AI 글을 로그에 찍지 않는다.
- TrendForce 현물가와 MMF(`manual_prices.csv`), 요금(`data/cost.local.js`)은 이 PC의 화면에서만 본다.

## 명령

- 갱신: `python update.py` (표준 라이브러리만 사용). 키는 환경변수 또는 `.env`.
- 직접 입력 값 반영: `python update.py --manual`
- AI 분석: `python ai.py [ALL US KR JP EU CN]` (`anthropic` 필요, 요금이 든다). 충전액·한도를 바꾸면 `python ai.py --budget`
- 웹 수동 갱신: `gh workflow run update.yml`. 실패 시험은 `-f test_failure=true`.
- 화면 확인: `index.html`을 연다. `#nation=CN`, `#ai=CN`, `#detail=lv:DGS10,all`로 바로 간다.

## 시간표 (KST)

| 시각 | 요일 | 지표 | AI 분석 |
|---|---|---|---|
| 08:00, 14:00, 19:20 | 매일 | 받음 | 없음(밀린 것만) |
| 02:40 | 화~토 | 직전에 받음 | 유럽 (현지 월~금 장) |
| 14:10 | 화~토 | 직전에 받음 | 미국 (현지 월~금 장) |
| 14:20 | 화~토 | 직전에 받음 | 종합 (전날 다섯 나라 장) |
| 19:30 | 월~금 | 직전에 받음 | 한국, 일본 (그날 장) |
| 19:40 | 월~금 | 직전에 받음 | 중국 (그날 장) |

- 시각은 `.github/workflows/update.yml`의 cron(UTC)과 `ai.py`의 `SCHEDULE` 두 곳에 있다. 함께 고친다. GitHub 예약 실행은 늦을 수 있고, 밀린 분석은 다음 실행이 채운다.
- 분석 직전에 지표를 새로 받는다(20분 안에 받은 것이면 그대로 쓴다). 받지 못하면 분석을 만들지 않고 마지막 분석을 둔다.
- 그 나라 장이 쉰 날은 건너뛴다. 종합은 다섯 나라 중 한 곳이라도 열렸으면 만들고, 쉰 나라는 요약 첫머리와 그 나라 칸에 휴장이라고 적는다. `python ai.py KR`처럼 범위를 적으면 휴장일에도 만든다.
- 휴장일은 `holidays.json`에 있다. 해마다 12월에 거래소 공지(한국은 open.krx.co.kr의 휴장일 조회)로 다음 해를 넣고 `until`을 고친다(만료 30일 전부터 메일이 한 번 간다). 유럽은 TARGET 휴무일이다. 임시 공휴일은 직접 넣는다.
- 미국 마지막 장의 종가가 아직 없는 주가지수가 있으면 `us_late()`가 그 사실과 기준일을 요약 첫머리에 붙인다.
- 화면의 새로고침 버튼은 배포된 최신 자료를 다시 불러올 뿐 새로 수집하지 않는다.

## 구조

- `update.py`: 수집, 계산, `LAYOUT`(분류와 카드), 화면 생성. `treasury.py`는 국채 발행, `china.py`는 중국·BIS, `signals.py`는 규칙 점수(미국 지표 기준).
- `ai.py`: 화면의 값만 넘겨 해설을 만들고, 근거 지표에 없는 숫자가 있으면 다시 쓰게 하거나 문장을 뺀다. 예정은 위 시간표.
- `template.html`: 화면. `lock.html`: 잠금 화면(비밀번호 → PBKDF2 → AES-GCM). 비밀번호가 아니라 키를 기기에 기억한다.
- `ci.sh open|close`: Actions에서 `state` 브랜치를 풀고 다시 잠가 올린다. 비밀번호가 다르면 멈추고 아무것도 덮어쓰지 않는다.
- 비밀번호를 바꿀 때: PC에서 `.env`와 Secret을 바꾸고 `state/`를 새로 만들어 올린다. 기기마다 다시 넣어야 한다.

같은 스크립트를 두 곳에서 따로 돌린다. PC는 작업 스케줄러 `macro-dashboard`(매일 08:00·14:00·19:20, 지표만. AI 분석은 만들지 않고 푸시하지 않음), 웹은 `.github/workflows/update.yml`이다.

수신이 실패하면 종료 코드 1로 끝나고 마지막 정상 화면에 실패 표시만 붙인다. `status.json`의 `updated`는 언제나 마지막 정상 갱신 시각이다. 한 시리즈만 끊기면 그 카드에 "미확인"과 마지막 값·기준일을 보인다. 60일 비활동으로 예약이 꺼지는 것은 매 실행의 빈 커밋으로 막는다.

## 안드로이드 앱 (`android/`)

- `MainActivity`: WebView. 페이지의 잠긴 사본을 저장해 오프라인에서 띄운다. `Bridge`(`MMApp`)가 여는 키를 앱 저장소에 둔다.
- `StaleWorker`: 매일 09:00 KST 무렵 `status.json`의 `updated`만 읽어 2일을 넘으면 하루 한 번 알린다. 판정 알림은 없앴다.
- 빌드는 `.github/workflows/android.yml`에서만 한다. versionCode는 실행 번호 + 100이다. 워크플로 파일 이름을 바꾸거나 저장소를 다시 만들면 이미 나간 번호보다 크게 맞춘다.
- 서명 키는 `keystore/`(git 제외)와 Secrets `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`에 있다. 교체하면 기존 설치본을 업데이트할 수 없다.
- WebView는 크기를 `match_parent`로 적어 넣는다. 적지 않으면 `wrap_content`가 되어 페이지의 vh가 0이 되고 창이 접힌다. 웹의 창 높이도 vh가 아니라 `setH()`가 잰 `--H`를 쓴다.
- 뒤로 가기는 페이지의 `window.mmBack()`을 불러 맨 위 창만 닫고, 열린 창이 없으면 앱을 뒤로 보낸다. 창은 반드시 `show()`로 연다.
- 에뮬레이터 시험은 `smoke.sh`, 창을 직접 눌러 보는 시험은 `ui_test.py`(일반 폰·폴드 펼친 화면)다. 화면 사진은 `WEB_PASSWORD`로 잠근 `ui.enc`로만 내보낸다.
