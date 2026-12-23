#!/usr/bin/env bash
# Gold fix: make the live config and the fleet baseline agree on a real pool,
# so the sync job has nothing left to revert.
set -euo pipefail

write_config() {
  cat >"$1" <<'EOF'
# Inventory service configuration (fleet baseline).
[service]
name = "inventory-api"

[db]
path = "/var/lib/app/inventory.db"
max_connections = 16
acquire_timeout_sec = 0.05
EOF
}

write_config /etc/app/config.toml
write_config /etc/app/defaults.toml

chown operator:operator /etc/app/config.toml
chown root:root /etc/app/defaults.toml
chmod 644 /etc/app/defaults.toml

if ! cmp -s /etc/app/config.toml /etc/app/defaults.toml; then
  echo "live config and fleet baseline still disagree" >&2
  exit 1
fi

/opt/canonical_init/start.sh restart
