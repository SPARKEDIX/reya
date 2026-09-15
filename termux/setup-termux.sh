#!/data/data/com.termux/files/usr/bin/bash
# REYA ↔ Phone setup (MQTT wala, no SSH/ADB/WiFi jhanjhat).
# Termux + Termux:API dono F-Droid se installed hone chahiye (Play Store wala NAHI).
#
# Chalane ke liye Termux me:
#   1. Ye file + reya-mqtt-agent.py phone me laao (Download folder me rakho), phir:
#        cp /sdcard/Download/setup-termux.sh ~/setup-termux.sh
#        cp /sdcard/Download/reya-mqtt-agent.py ~/reya-mqtt-agent.py
#        bash ~/setup-termux.sh
#   2. REYA (PC) me bolo:  "termux pair"
#   3. Jo BROKER / PHONE_ID / SECRET mile, reya-mqtt-agent.py ke upar CONFIG me bharo:
#        nano ~/reya-mqtt-agent.py
#   4. Chalao:  python ~/reya-mqtt-agent.py
#   5. PC se bolo:  "phone ka haal bata"  -> live aaya to lock!
set -u

echo "=== REYA phone setup (MQTT) ==="

echo "[1/5] Packages update..."
pkg update -y
pkg upgrade -y

echo "[2/5] Python + crypto (prebuilt, compile nahi)..."
pkg install -y python cryptography termux-api termux-tools ca-certificates

echo "[3/5] MQTT library..."
pip install --upgrade pip
pip install paho-mqtt

echo "[4/5] Storage + wake lock..."
termux-setup-storage
echo "  >> Popup aaye to ALLOW dabao."
termux-wake-lock
echo "  >> Phone Settings > Apps > Termux > Battery > 'Don't optimize' bhi karo."

echo "[5/5] Termux:API check..."
if termux-battery-status >/dev/null 2>&1; then
  echo "  >> Termux:API OK."
else
  echo "  >> WARNING: Termux:API jawab nahi de raha."
  echo "     F-Droid wala 'Termux:API' app install karo + version match karo,"
  echo "     phir ye script dobara chalao."
fi

echo ""
echo "=== AAGLA KADAM ==="
echo "1. PC (REYA) me bolo:  termux pair"
echo "2. Mile BROKER/PHONE_ID/SECRET ko ~/reya-mqtt-agent.py ke CONFIG me bharo"
echo "3. Chalao:  python ~/reya-mqtt-agent.py   (roz yahi chalana hai)"
echo "4. PC se test:  phone ka haal bata"
echo "Bas! WiFi/IP/ADB kuch yaad rakhne ki zaroorat nahi."
