#!/usr/bin/env bash
# 에뮬레이터에서 설치, 잠금 화면, 온라인·오프라인 화면, 갱신 지연 알림을 확인한다 (CI 전용).
# 저장소가 공개라 화면 사진은 WEB_PASSWORD로 잠근 ui.enc로만 내보낸다.
set -Eeuo pipefail
trap 'echo "실패: $LINENO행: $BASH_COMMAND"' ERR
APK=$1
PKG=com.servetech.macromonitor
IMG="system-images;android-35;google_apis;x86_64"
PREFS=/data/data/$PKG/shared_prefs/state.xml
SDK="$ANDROID_HOME/cmdline-tools/latest/bin"
export PATH="$SDK:$ANDROID_HOME/emulator:$ANDROID_HOME/platform-tools:$PATH"
export ANDROID_AVD_HOME="$HOME/.android/avd" # avdmanager와 emulator의 기본 경로가 다르다
mkdir -p shots "$ANDROID_AVD_HOME"

sudo chmod 666 /dev/kvm
(yes 2> /dev/null || true) | sdkmanager --install "$IMG" emulator platform-tools > /dev/null
echo no | avdmanager create avd -n t -k "$IMG" -d pixel_6 > /dev/null
emulator -avd t -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect > shots/emulator.log 2>&1 &
EMU=$!
for ((i = 0; ; i++)); do
  [ "$(adb shell getprop sys.boot_completed 2> /dev/null | tr -d '\r')" = 1 ] && break
  if ((i > 100)) || ! kill -0 $EMU 2> /dev/null; then
    echo "실패: 에뮬레이터 부팅"; adb devices; tail -40 shots/emulator.log; exit 1
  fi
  sleep 3
done
echo "통과: 에뮬레이터 부팅"
for i in 1 2 3 4 5; do adb root > /dev/null 2>&1 && break; sleep 3; done # 부팅 직후에는 한두 번 실패할 수 있다
sleep 3; adb wait-for-device

wait_for() { # 설명, 초, 명령
  local what=$1 sec=$2; shift 2
  for ((i = 0; i < sec; i += 2)); do if "$@" > /dev/null 2>&1; then echo "통과: $what"; return; fi; sleep 2; done
  echo "실패: $what"; adb logcat -d | grep -E "E AndroidRuntime|MacroMonitor|$PKG" | tail -40
  adb shell dumpsys connectivity | grep -m3 -E "Active default|VALIDATED" | cut -c1-300; adb shell ping -c1 -W3 servetech67-gif.github.io || true; exit 1
}
start() { adb shell am start -W -n $PKG/.MainActivity > /dev/null; }
ui_has() { adb shell uiautomator dump /sdcard/ui.xml > /dev/null 2>&1; adb shell cat /sdcard/ui.xml | grep -q "$1"; }
stale() { adb shell dumpsys notification --noredact | grep -q "갱신이 2일 넘게 멈췄습니다"; }

adb install "$APK"
adb shell pm grant $PKG android.permission.POST_NOTIFICATIONS
start
wait_for "잠금 화면" 90 ui_has "비밀번호"
# 비밀번호 넣기는 크롬에서 시험했다. 여기서는 비밀번호로 만든 키를 앱 저장소에 넣어 그다음부터를 본다
adb shell am force-stop $PKG
python3 android/smoke_key.py > prefs.xml
OWNER=$(adb shell stat -c %u:%g /data/data/$PKG | tr -d '\r')
adb push prefs.xml /data/local/tmp/p.xml > /dev/null
rm prefs.xml
adb shell mkdir -p /data/data/$PKG/shared_prefs
adb shell cp /data/local/tmp/p.xml $PREFS
adb shell rm /data/local/tmp/p.xml
adb shell chown -R "$OWNER" /data/data/$PKG/shared_prefs
adb shell restorecon -R /data/data/$PKG/shared_prefs
start
wait_for "온라인 화면" 90 ui_has "투자 권유가 아니다"
wait_for "화면 사본 저장" 30 adb shell test -s /data/data/$PKG/files/last.html
if adb shell grep -q sections /data/data/$PKG/files/last.html; then echo "실패: 사본이 잠겨 있지 않음"; exit 1; fi

# 실제 앱에서 창을 눌러 열고 닫는다 (일반 폰, 폴드 펼친 화면)
mkdir -p shots/ui; python3 -m pip install -q --break-system-packages pillow websocket-client
UI=0; python3 android/ui_test.py shots/ui || UI=1
tar -C shots -c ui | openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -pass env:WEB_PASSWORD -out ui.enc
[ $UI = 0 ] || { echo "실패: 창 시험"; exit 1; }

adb shell cmd connectivity airplane-mode enable
sleep 3
adb shell am force-stop $PKG
adb logcat -c
start
wait_for "오프라인 화면" 60 ui_has "투자 권유가 아니다"
# 에뮬레이터 자체의 연결이 가끔 살아나지 않으므로, 기기가 온라인이 된 뒤부터 앱을 본다
device_online() { adb shell ping -c1 -W3 servetech67-gif.github.io || adb logcat -d | grep -q 'MacroMonitor: 온라인 화면 저장'; }
for try in 1 2 3; do
  if ((try > 1)); then
    echo "에뮬레이터 연결 재시도 $try"
    adb shell cmd connectivity airplane-mode enable; sleep 3
  fi
  adb shell cmd connectivity airplane-mode disable # 끝까지 안 살아나도 비행기 모드를 켠 채로 두지 않는다
  for ((i = 0; i < 20; i++)); do device_online > /dev/null 2>&1 && break 2; sleep 2; done
done
wait_for "연결 복구 뒤 자동 새로고침" 90 bash -c "adb logcat -d | grep -q 'MacroMonitor: 온라인 화면 저장' "

# 2일을 넘겼을 때만 알리는지: 시계를 다음 09:05 KST 뒤로 옮겨 작업을 깨운다
adb shell settings put global auto_time 0
next_day() { # n일 뒤 09:05 KST = 00:05 UTC
  adb shell am force-stop $PKG
  adb shell date -u "$(date -u -d "+$1 day" +%m%d)0005$(date -u -d "+$1 day" +%Y).00" > /dev/null
  adb logcat -c
  start
}
checked() { adb logcat -d | grep -q "MacroMonitor: 갱신 시각 확인"; }
next_day 1
wait_for "갱신 시각 확인 작업 실행" 120 checked
sleep 3
if stale; then echo "실패: 2일이 안 됐는데 갱신 지연 알림이 옴"; exit 1; fi
echo "통과: 2일 이내에는 갱신 지연 알림 없음"

next_day 3
wait_for "2일 초과 갱신 지연 알림" 120 stale
adb shell input keyevent HOME
sleep 8 # 배너가 떠 있는 동안에는 알림창이 열리지 않을 수 있다
shade_shows() { adb shell cmd statusbar expand-notifications; sleep 2; ui_has 'text="갱신이 2일'; }
wait_for "알림창에 표시" 60 shade_shows

# 알림을 눌러 앱이 열리는지 (좌표는 방금 확인한 화면에서 읽는다)
XY=$(adb shell cat /sdcard/ui.xml | grep -oE 'text="갱신이 2일[^>]*bounds="\[[0-9]+,[0-9]+\]\[[0-9]+,[0-9]+\]"' | head -1 | sed -E 's/.*\[([0-9]+),([0-9]+)\]\[([0-9]+),([0-9]+)\]"/\1 \2 \3 \4/')
read -r a b c d <<< "$XY"
adb shell input tap $(((a + c) / 2)) $(((b + d) / 2))
in_front() { adb shell dumpsys activity activities | grep -E "ResumedActivity" | grep -q $PKG; }
wait_for "알림을 누르면 앱 열림" 30 in_front
if adb logcat -d | grep -A3 "FATAL EXCEPTION" | grep -q $PKG; then echo "실패: 앱 충돌"; exit 1; fi
adb emu kill || true
