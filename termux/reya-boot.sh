#!/data/data/com.termux/files/usr/bin/sh
# REYA boot entry — ~/.termux/boot/00-reya naam se rakho (chmod +x).
# Reboot pe Termux:Boot ise khud chalayega: wake-lock + agent background me.
termux-wake-lock
nohup bash "$HOME/reya-run.sh" >/dev/null 2>&1 &
