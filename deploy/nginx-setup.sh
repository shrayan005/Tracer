#!/usr/bin/env bash
# Install Tracer's nginx site and get its HTTPS certificate (Ubuntu / Debian VM). Run from the repo root:
#   sudo ./deploy/nginx-setup.sh you@example.com
# Safe to run again: it reinstalls the site and keeps the existing certificate until it is due for renewal.
# Before running: the domain's DNS A record points at this VM, and ports 80 + 443 are open.
set -euo pipefail

DOMAIN=trace.devfagoon.online
EMAIL=${1:?usage: sudo bash deploy/nginx-setup.sh EMAIL (for certificate expiry notices)}
HERE=$(cd "$(dirname "$0")" && pwd)

if ! command -v nginx >/dev/null || ! command -v certbot >/dev/null; then
    apt-get update
    apt-get install -y nginx certbot python3-certbot-nginx
fi

install -m 644 "$HERE/nginx/$DOMAIN.conf" "/etc/nginx/sites-available/$DOMAIN.conf"
ln -sf "/etc/nginx/sites-available/$DOMAIN.conf" "/etc/nginx/sites-enabled/$DOMAIN.conf"
nginx -t
systemctl reload nginx

# --nginx: proves the domain over port 80, then adds the HTTPS block + redirect to the site file above.
# Renewal is automatic (certbot's systemd timer); check it with: sudo certbot renew --dry-run
certbot --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --non-interactive --redirect --keep-until-expiring

echo "nginx + HTTPS ready for https://$DOMAIN (502 until the containers run: ./deploy/up.sh)"
