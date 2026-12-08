#!/usr/bin/env bash
# ==============================================================================
# Sync Google-owned IP ranges for an optional Nginx allowlist.
# Uses goog.json MINUS cloud.json: cloud.json holds Google Cloud *customer* ranges, which any
# GCP user can rent, so allowing them would admit anyone with a VM. This allowlist is defence
# in depth only; the gateway's auth token is the real access control.
# Recommended cron: 0 4 * * * /opt/gemini-mcp-gateway/deploy/vps-relay/update-google-ips.sh
# ==============================================================================
set -euo pipefail

OUTPUT_FILE="${1:-/etc/nginx/snippets/google-ips.conf}"
TMP_FILE="$(mktemp)"

cleanup() {
    rm -f "$TMP_FILE"
}
trap cleanup EXIT

python3 - << 'PYEOF' > "$TMP_FILE"
import ipaddress
import json
import urllib.request

def load(url):
    req = urllib.request.Request(url, headers={"User-Agent": "gemini-windows-mcp-gateway/1.1"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    nets = []
    for item in data.get("prefixes", []):
        cidr = item.get("ipv4Prefix") or item.get("ipv6Prefix")
        if cidr:
            nets.append(ipaddress.ip_network(cidr, strict=False))  # strict syntax validation
    return nets

goog = load("https://www.gstatic.com/ipranges/goog.json")
cloud = load("https://www.gstatic.com/ipranges/cloud.json")

result = []
for net in goog:
    pieces = [net]
    for c in cloud:
        if c.version != net.version:
            continue
        nxt = []
        for p in pieces:
            if c.supernet_of(p) or c == p:
                continue
            if p.supernet_of(c):
                nxt.extend(p.address_exclude(c))
            else:
                nxt.append(p)
        pieces = nxt
    result.extend(pieces)

collapsed = list(ipaddress.collapse_addresses([n for n in result if n.version == 4])) + \
            list(ipaddress.collapse_addresses([n for n in result if n.version == 6]))
print("# Auto-generated: Google-owned ranges (goog.json minus cloud.json)")
for net in collapsed:
    print(f"allow {net};")
PYEOF

if [[ ! -s "$TMP_FILE" ]]; then
    echo "ERROR: Generated allowlist is empty; aborting." >&2
    exit 1
fi

# Validate the new list before activating it; roll back on failure.
BACKUP_FILE=""
if [[ -f "$OUTPUT_FILE" ]]; then
    BACKUP_FILE="$(mktemp)"
    cp -p "$OUTPUT_FILE" "$BACKUP_FILE"
fi
install -m 0644 "$TMP_FILE" "$OUTPUT_FILE"
if ! nginx -t; then
    echo "ERROR: nginx -t failed with the new allowlist; restoring the previous one." >&2
    if [[ -n "$BACKUP_FILE" ]]; then cp -p "$BACKUP_FILE" "$OUTPUT_FILE"; else rm -f "$OUTPUT_FILE"; fi
    rm -f "$BACKUP_FILE"
    exit 1
fi
rm -f "$BACKUP_FILE"
systemctl reload nginx
echo "Updated $OUTPUT_FILE and reloaded Nginx successfully."
