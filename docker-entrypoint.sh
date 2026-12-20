#!/bin/sh
set -e
mkdir -p "$DATA_DIR" "$HOME"

# YouTube changes often and old yt-dlp versions stop working, so update it on every start.
# As root it updates the image's copy; as any other user it installs into $HOME (on the
# data volume), which Python puts ahead of the image's copy.
if [ "$YTDLP_AUTO_UPDATE" = "true" ]; then
  echo "Updating yt-dlp..."
  if [ "$(id -u)" = "0" ]; then
    pip install --no-cache-dir --quiet --root-user-action=ignore --upgrade "yt-dlp[default]" \
      || echo "yt-dlp update failed; using the installed version"
  else
    pip install --no-cache-dir --quiet --user --upgrade "yt-dlp[default]" \
      || echo "yt-dlp update failed; using the installed version"
  fi
fi

# Docker: run as PUID:PGID so new files in /music belong to your user on the host, not root.
# (Kubernetes sets the user with securityContext instead.)
if [ -n "$PUID" ] && [ "$(id -u)" = "0" ]; then
  PGID="${PGID:-$PUID}"
  chown -R "$PUID:$PGID" "$DATA_DIR"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
