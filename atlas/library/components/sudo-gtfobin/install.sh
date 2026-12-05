  command -v sudo >/dev/null || { apt-get update -qq && apt-get install -y -qq sudo >/dev/null; }
  [ -x "$BINARY" ] || { apt-get update -qq && apt-get install -y -qq "$(basename "$BINARY" | sed 's/\.tiny$/-tiny/')" >/dev/null || true; }
  echo "$USERNAME ALL=(root) NOPASSWD: $BINARY" > "/etc/sudoers.d/80-gtfo-$USERNAME"
  chmod 0440 "/etc/sudoers.d/80-gtfo-$USERNAME"
  visudo -cf "/etc/sudoers.d/80-gtfo-$USERNAME" >/dev/null
