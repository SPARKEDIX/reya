#!/data/data/com.termux/files/usr/bin/bash
# Button: Agent START (agar band ho to chalao, chal raha ho to kuch nahi)
if pgrep -f reya-mqtt-agent.py >/dev/null 2>&1; then
  termux-toast "Agent pehle se chal raha hai"
else
  termux-wake-lock 2>/dev/null
  nohup bash ~/reya-run.sh >/dev/null 2>&1 &
  sleep 3
  termux-toast "Agent start ho gaya"
fi
