  mkdir -p "$(dirname "$FILE_PATH")"
  printf '%s\n' "$VALUE" > "$FILE_PATH"
  chown "$OWNER": "$FILE_PATH"
  chmod "$MODE" "$FILE_PATH"
