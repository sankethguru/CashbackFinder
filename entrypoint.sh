#!/bin/sh
# Run as PUID:PGID so files in the bind-mounted appdata folder belong to your user.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
mkdir -p /data
if [ "$(id -u)" = "0" ]; then
  chown -R "$PUID:$PGID" /data 2>/dev/null || echo "warning: could not chown /data (continuing)"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
