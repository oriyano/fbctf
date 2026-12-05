  apt-get update -qq && apt-get install -y -qq nginx >/dev/null
  mkdir -p "$ROOT"
  [ -f "$ROOT/index.html" ] || printf '<!doctype html><title>%s</title><h1>%s</h1>\n' "$TITLE" "$TITLE" > "$ROOT/index.html"
  ai=off; [ "$AUTOINDEX" = "true" ] && ai=on
  cat > /etc/nginx/sites-available/default <<CONF
server {
  listen $PORT default_server;
  root $ROOT;
  index index.html;
  autoindex $ai;
  location / { try_files \$uri \$uri/ =404; }
}
CONF
  systemctl enable nginx >/dev/null
