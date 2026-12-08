#!/bin/sh
# Cloud volumes are mounted owned by root: hand /data to the kb user, then drop root.
set -e
if [ "$(id -u)" = "0" ]; then
  chown -R kb:kb /data
  exec setpriv --reuid=kb --regid=kb --init-groups "$@"
fi
exec "$@"
