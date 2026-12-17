#!/bin/bash
# service.sh start | stop | status | log     Runs the bot under launchd: it starts with the Mac and restarts after a crash.
H="$(cd "$(dirname "$0")/.." && pwd)"; L=com.linkedin-autoreply; P="$HOME/Library/LaunchAgents/$L.plist"; U="gui/$(id -u)"
case "$1" in
  start)
    mkdir -p "$HOME/Library/LaunchAgents"
    cat > "$P" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>$L</string>
<key>ProgramArguments</key><array><string>/usr/bin/caffeinate</string><string>-is</string><string>$H/.venv/bin/python</string><string>$H/app/bot.py</string></array>
<key>EnvironmentVariables</key><dict><key>LI_HOME</key><string>$H</string><key>PATH</key><string>$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
<key>WorkingDirectory</key><string>$H</string>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>60</integer>
<key>StandardOutPath</key><string>/dev/null</string><key>StandardErrorPath</key><string>$H/data/launchd.err</string>
</dict></plist>
PLIST
    launchctl bootout "$U/$L" 2>/dev/null; sleep 1
    launchctl bootstrap "$U" "$P" && echo "started" ;;
  stop) launchctl bootout "$U/$L" && rm -f "$P" && echo "stopped" ;;
  status) launchctl print "$U/$L" 2>/dev/null | grep -E "state =|pid =" || echo "not running"; tail -3 "$H/data/bot.log" ;;
  log) tail -f "$H/data/bot.log" ;;
  *) echo "service.sh start | stop | status | log" ;;
esac
