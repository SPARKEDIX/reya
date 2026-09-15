#!/data/data/com.termux/files/usr/bin/bash
# Button: Agent RESTART (naya code load; 5 sec me wapas)
pkill -f reya-mqtt-agent.py 2>/dev/null
termux-toast "Agent restart ho raha, 5 sec ruko"
