#!/usr/bin/with-contenv bashio
# Crop Steering Controller entrypoint. SUPERVISOR_TOKEN is injected because homeassistant_api: true.
# Start nginx (serves the dashboards on the ingress port; it daemonizes and returns),
# then run the engine as the foreground/main process so its SIGTERM safe-valve-off still
# fires when the add-on is stopped. nginx is a static file server — if it ever dies the
# UI is briefly down but the engine is unaffected.
# nginx's port has no login of its own, so a standalone container (compose sets F2_RUNTIME=container)
# runs it only when F2_SERVE_UI=1 asks for it. Anything else keeps it, as the Home Assistant app (behind
# ingress) needs it, so an app that lost config.yaml's `environment:` still has its dashboard.
cd /app
# Start nginx in HA add-on mode (behind Supervisor ingress) or when a standalone container
# explicitly opts in via F2_SERVE_UI=1. Apply the Supervisor-only IP allowlist in add-on mode,
# and allow Docker bridge/loopback RFC1918 clients when explicitly enabled in container mode
# (docker-compose binds the host port to 127.0.0.1:8420:8420).
if [ "${F2_RUNTIME:-}" != "container" ] || [ "${F2_SERVE_UI:-0}" = "1" ]; then
  if [ "${F2_RUNTIME:-}" = "container" ]; then
    printf 'allow 127.0.0.1;\nallow ::1;\nallow 10.0.0.0/8;\nallow 172.16.0.0/12;\nallow 192.168.0.0/16;\ndeny all;\n' > /tmp/nginx-access.conf
  else
    printf 'allow 172.30.32.2;\nallow 127.0.0.1;\ndeny all;\n' > /tmp/nginx-access.conf
  fi
  nginx || echo "[Crop Steering Controller] nginx failed to start — web UI unavailable, engine continues"
fi
if [ "$(id -u)" = "0" ] && command -v su-exec >/dev/null 2>&1 && id cropsteering >/dev/null 2>&1; then
  can_drop=1
  for secret_var in HA_TOKEN_FILE ANTHROPIC_API_KEY_FILE OPENAI_API_KEY_FILE; do
    secret_path="$(printenv "$secret_var" 2>/dev/null || true)"
    if [ -n "$secret_path" ] && [ -e "$secret_path" ] && [ ! -d "$secret_path" ] && ! su-exec cropsteering test -r "$secret_path"; then
      can_drop=0
      break
    fi
  done
  if [ "$can_drop" = "1" ]; then
    data_dir="${F2_DATA_DIR:-/data}"
    mkdir -p "$data_dir" && chown -R cropsteering:cropsteering "$data_dir" /tmp 2>/dev/null || true
    if su-exec cropsteering test -w "$data_dir"; then
      exec su-exec cropsteering python3 controller.py
    fi
  fi
fi
exec python3 controller.py
