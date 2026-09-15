#!/data/data/com.termux/files/usr/bin/sh
# REYA crash-proof runner — agent mare to 5 sec me zinda.
while true; do
  python "$HOME/reya-mqtt-agent.py"
  sleep 5
done
