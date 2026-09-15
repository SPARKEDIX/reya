#!/data/data/com.termux/files/usr/bin/bash
# REYA Mission Mode — bahar recording (net ho ya na ho, farak nahi).
#   start  : har 2 min photo + har ~1 min audio tukda, date folder me
#   stop   : loop roko, manifest likho, wake-lock chhodo
#   status : chal raha ya nahi + counts
#   test   : 1 photo + 8 sec audio karke sizes batao (self-check)
#
# Chalane ke tareeke: home-screen buttons (Mission-Start/Stop),
# REYA voice ("mission start"), ya seedha:  bash ~/mission.sh start
#
# Battery guard: 20% pe slow, 15% pe sirf-audio, 10% pe auto-stop.
# Storage guard: 1GB cap — sabse purana UPLOADED mission udao (local me).
# Files: /sdcard/REYA-Mission/<YYYY-MM-DD_HHMM>/  (ADB se kheenchne layak jagah)

MROOT="/sdcard/REYA-Mission"
STATE="$HOME/.mission-state"
CAP_MB=1024

now_ts() { date +%s; }
day_ts() { date +%Y-%m-%d_%H%M; }

running_dir() { [ -f "$STATE" ] && cat "$STATE" 2>/dev/null || echo ""; }

batt_pct() {
  termux-battery-status 2>/dev/null | grep -o '"percentage": *[0-9]*' | grep -o '[0-9]*'
}

mroot_mb() { du -sm "$MROOT" 2>/dev/null | cut -f1; }

cleanup_old() {
  # Cap ke upar ho to sabse purana mission udao (jo upload-nishan wala ho ya sabse purana)
  [ "$(mroot_mb)" -lt "$CAP_MB" ] && return 0
  oldest=$(ls -1 "$MROOT" 2>/dev/null | grep -E '^[0-9]{4}-' | head -1)
  [ -n "$oldest" ] && rm -rf "$MROOT/$oldest" && \
    termux-notification -t "Mission" -c "Jagah banayi: $oldest hataya" 2>/dev/null
}

do_photo() {
  d="$1"
  termux-camera-photo -c 0 "$d/IMG_$(now_ts).jpg" >/dev/null 2>&1
}

do_audio() {
  d="$1"; secs="$2"
  # -l SECONDS me hai. timeout sirf backstop (kabhi atke to loop na ruke).
  timeout $((secs + 20)) termux-microphone-record -f "$d/AUD_$(now_ts).m4a" -l "$secs" >/dev/null 2>&1
  termux-microphone-record -q >/dev/null 2>&1
}

write_manifest() {
  d="$1"; why="$2"
  np=$(ls "$d"/IMG_* 2>/dev/null | wc -l)
  na=$(ls "$d"/AUD_* 2>/dev/null | wc -l)
  echo "{\"start\":\"$(basename $d)\",\"end\":\"$(date '+%Y-%m-%d %H:%M')\",\"why\":\"$why\",\"photos\":$np,\"audios\":$na}" > "$d/mission.json"
  echo "$np photo, $na audio"
}

loop() {
  d="$1"; i=0
  echo "$d" > "$STATE"
  termux-wake-lock 2>/dev/null
  termux-notification -t "Mission ON" -c "Recording: photo/2min + audio" 2>/dev/null
  while [ "$(running_dir)" = "$d" ]; do
    i=$((i + 1))
    pct=$(batt_pct); [ -z "$pct" ] && pct=100
    if [ "$pct" -le 10 ]; then
      echo "" > "$STATE"
      write_manifest "$d" "battery-low-auto-stop" > /dev/null
      termux-notification -t "Mission STOP" -c "Battery 10% — khud ruk gaya" 2>/dev/null
      termux-wake-unlock 2>/dev/null
      return 0
    fi
    if [ "$pct" -gt 15 ]; then
      # photo: normal 2min, battery<=20 ho to 10min
      if [ "$pct" -gt 20 ] || [ $((i % 5)) -eq 0 ]; then
        do_photo "$d"
      fi
    fi
    do_audio "$d" 55
    cleanup_old
  done
  write_manifest "$d" "stopped"
  termux-wake-unlock 2>/dev/null
}

case "${1:-status}" in
  start)
    cur=$(running_dir)
    if [ -n "$cur" ]; then echo "Pehle se chal raha: $cur"; exit 0; fi
    d="$MROOT/$(day_ts)"
    mkdir -p "$d"
    echo "{\"start\":\"$(basename $d)\",\"phone\":\"mission\"}" > "$d/mission.json"
    nohup bash "$0" loop "$d" >/dev/null 2>&1 &
    termux-toast "Mission start ho gaya" 2>/dev/null
    echo "START $d"
    ;;
  loop) loop "$2" ;;
  stop)
    cur=$(running_dir)
    if [ -z "$cur" ]; then echo "Mission chal hi nahi raha."; exit 0; fi
    echo "" > "$STATE"
    sleep 65
    termux-toast "Mission ruk gaya" 2>/dev/null
    echo "STOP $cur"
    ;;
  status)
    cur=$(running_dir)
    if [ -z "$cur" ]; then echo "Mission OFF hai."; exit 0; fi
    np=$(ls "$cur"/IMG_* 2>/dev/null | wc -l)
    na=$(ls "$cur"/AUD_* 2>/dev/null | wc -l)
    echo "Mission ON: $cur | $np photo, $na audio | battery $(batt_pct)%"
    ;;
  test)
    d="$MROOT/_test"; mkdir -p "$d"; rm -f "$d"/*
    do_photo "$d"
    timeout 30 termux-microphone-record -f "$d/AUD_test.m4a" -l 8 >/dev/null 2>&1
    termux-microphone-record -q >/dev/null 2>&1
    ls -l "$d" | tail -3
    ;;
  *) echo "use: start|stop|status|test" ;;
esac
