#!/usr/bin/env bash
# Install Tracer's nginx site with HTTPS (Ubuntu / Debian VM). Run from the repo root:
#   sudo bash deploy/nginx-setup.sh you@example.com        (or: make nginx EMAIL=you@example.com)
# Safe to run again: the certificate is only requested when there is none yet.
# Before running: the domain's DNS A record points at this VM, and ports 80 + 443 are open.
#
# The certificate is fetched with `certbot certonly` and the site file (complete, with its HTTPS block) is ours:
# `certbot --nginx` editing the site itself left it without an HTTPS block on the VM (9 Dec 2026).
set -euo pipefail

DOMAIN=trace.devfagoon.online
EMAIL=${1:?usage: sudo bash deploy/nginx-setup.sh EMAIL (for certificate expiry notices)}
HERE=$(cd "$(dirname "$0")" && pwd)
SITE=/etc/nginx/sites-available/$DOMAIN.conf

if ! command -v nginx >/dev/null || ! command -v certbot >/dev/null; then
    apt-get update
    apt-get install -y nginx certbot python3-certbot-nginx
fi
grep -q "sites-enabled" /etc/nginx/nginx.conf || { echo "nginx.conf does not include sites-enabled/: add the site by hand"; exit 1; }

if [ ! -f "/etc/letsencrypt/live/$DOMAIN/fullchain.pem" ]; then
    # 1. a plain HTTP site for the name, so Let's Encrypt can reach this server through nginx
    printf 'server {\n    listen 80;\n    listen [::]:80;\n    server_name %s;\n    location / { return 404; }\n}\n' \
        "$DOMAIN" > "$SITE"
    ln -sf "$SITE" "/etc/nginx/sites-enabled/$DOMAIN.conf"
    nginx -t && systemctl reload nginx
    # 2. the certificate only: certbot does not touch the site files
    certbot certonly --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --non-interactive
fi
# certbot's shared TLS settings (written by the nginx plugin; present once any certificate was made with it)
[ -f /etc/letsencrypt/options-ssl-nginx.conf ] || { echo "missing /etc/letsencrypt/options-ssl-nginx.conf"; exit 1; }

# 3. the real site: HTTP -> HTTPS redirect + the HTTPS server
install -m 644 "$HERE/nginx/$DOMAIN.conf" "$SITE"
ln -sf "$SITE" "/etc/nginx/sites-enabled/$DOMAIN.conf"
nginx -t
systemctl reload nginx

# renewal is automatic (certbot's systemd timer); check it with: sudo certbot renew --dry-run
echo "nginx + HTTPS ready for https://$DOMAIN (502 until the containers run: make up)"
