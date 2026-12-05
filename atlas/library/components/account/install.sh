  id "$NAME" >/dev/null 2>&1 || useradd -m -s "$LOGIN_SHELL" "$NAME"
  echo "$NAME:$PASSWORD" | chpasswd
  case "$SUDO" in
    all)          echo "$NAME ALL=(ALL) ALL" > "/etc/sudoers.d/90-$NAME" ;;
    nopasswd-all) echo "$NAME ALL=(ALL) NOPASSWD: ALL" > "/etc/sudoers.d/90-$NAME" ;;
  esac
  [ -f "/etc/sudoers.d/90-$NAME" ] && chmod 0440 "/etc/sudoers.d/90-$NAME" || true
