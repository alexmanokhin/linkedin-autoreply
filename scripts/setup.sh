#!/bin/bash
# Installs the bot into ~/linkedin-autoreply (or $LI_HOME). Safe to run again: your files are never overwritten.
set -e
SRC="$(cd "$(dirname "$0")/.." && pwd)"
HOME_DIR="${LI_HOME:-$HOME/linkedin-autoreply}"
command -v python3 >/dev/null || { echo "python3 is missing: xcode-select --install"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is needed"; exit 1; }
[ -d "/Applications/Google Chrome.app" ] || { echo "Install Google Chrome first"; exit 1; }
command -v claude >/dev/null || [ -x "$HOME/.local/bin/claude" ] || { echo "Claude Code is missing: curl -fsSL https://claude.ai/install.sh | bash"; exit 1; }
mkdir -p "$HOME_DIR/data" "$HOME_DIR/app"
chmod 700 "$HOME_DIR" "$HOME_DIR/data"
cp "$SRC"/scripts/*.py "$SRC"/scripts/service.sh "$HOME_DIR/app/"
for f in config.json materials.json facts.md playbook.md do_not_contact.txt env.example; do
  t="$f"; [ "$f" = env.example ] && t=".env"
  [ -e "$HOME_DIR/$t" ] || cp "$SRC/templates/$f" "$HOME_DIR/$t"
done
chmod 600 "$HOME_DIR/.env"
[ -d "$HOME_DIR/.venv" ] || python3 -m venv "$HOME_DIR/.venv"
"$HOME_DIR/.venv/bin/pip" -q install "websockets>=12"
echo "Installed in $HOME_DIR"
echo "Next: fill in config.json, materials.json, facts.md, playbook.md, then run"
echo "  $HOME_DIR/.venv/bin/python $HOME_DIR/app/bot.py --check"
