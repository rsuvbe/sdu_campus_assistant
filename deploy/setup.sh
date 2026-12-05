#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 VM (Oracle Cloud "Always Free" Ampere A1 or any other)
# for the site. Run as the default user (ubuntu), which has sudo:
#   curl -fsSL https://raw.githubusercontent.com/rsuvbe/sdu_campus_assistant/main/deploy/setup.sh | bash
# Then fill /srv/sdu-campus-assistant/deploy/.env and start the site (docs/deploy-oracle.md).
set -euo pipefail
REPO=https://github.com/rsuvbe/sdu_campus_assistant.git
DIR=/srv/sdu-campus-assistant

echo "== Docker"
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl git iptables-persistent docker.io docker-compose-v2 unattended-upgrades
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"

echo "== Firewall: let HTTP and HTTPS in"
# Oracle's Ubuntu images ship iptables rules that reject everything but SSH; the cloud's
# security list (docs/deploy-oracle.md, step 3) must also allow 80 and 443.
for port in 80 443; do
  sudo iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null \
    || sudo iptables -I INPUT 5 -p tcp --dport "$port" -m state --state NEW -j ACCEPT
done
sudo iptables -C INPUT -p udp --dport 443 -j ACCEPT 2>/dev/null || sudo iptables -I INPUT 5 -p udp --dport 443 -j ACCEPT
sudo netfilter-persistent save

echo "== The code"
sudo mkdir -p "$DIR" && sudo chown "$USER:$USER" "$DIR"
if [ ! -d "$DIR/.git" ]; then git clone "$REPO" "$DIR"; fi
[ -f "$DIR/deploy/.env" ] || { cp "$DIR/deploy/env.example" "$DIR/deploy/.env"; chmod 600 "$DIR/deploy/.env"; }

echo
echo "Done. Next: log out and back in (for the docker group), fill $DIR/deploy/.env, then:"
echo "  cd $DIR && docker compose -f deploy/compose.yml up -d --build"
