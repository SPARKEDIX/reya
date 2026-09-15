#!/data/data/com.termux/files/usr/bin/bash
# Button: Mission ka haal toast me
out=$(bash ~/mission.sh status 2>&1)
termux-toast "$out"
