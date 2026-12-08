#!/data/data/com.termux/files/usr/bin/bash
# Instalator OLX Sniper dla Termuxa
set -e
cd "$(dirname "$0")"
DIR="$(pwd)"

echo "== Instaluję Pythona =="
pkg install -y python >/dev/null

# losowy temat ntfy, jeśli nie ustawiony
if grep -q "ZMIEN-NA-SWOJ" config.json; then
  TOPIC="olx-$(python -c 'import secrets,string;print("".join(secrets.choice(string.ascii_lowercase+string.digits) for _ in range(12)))')"
  sed -i "s/kuba-olx-ZMIEN-NA-SWOJ-LOSOWY-123/$TOPIC/" config.json
fi
TOPIC=$(python -c "import json;print(json.load(open('config.json'))['ntfy_topic'])")

# skrót: komenda "sniper"
cat > "$PREFIX/bin/sniper" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
cd "$DIR"
termux-wake-lock 2>/dev/null || true
python olx_sniper.py "\$@"
EOF
chmod +x "$PREFIX/bin/sniper"

# skrót na pulpit (aplikacja Termux:Widget, opcjonalnie)
mkdir -p ~/.shortcuts
printf '#!/data/data/com.termux/files/usr/bin/bash\nsniper\n' > ~/.shortcuts/OLX-Sniper
chmod +x ~/.shortcuts/OLX-Sniper

echo
echo "================ GOTOWE ================"
echo "1) W aplikacji ntfy zasubskrybuj temat:"
echo "      $TOPIC"
echo "2) Test powiadomienia:   sniper test"
echo "3) Start:                sniper"
echo "4) Panel w przeglądarce: http://localhost:8080"
echo "========================================"
