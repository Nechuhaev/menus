#!/bin/bash
# Сторож сайту (cron раз на 2 хв): контейнер menus-web* не відповідає 3 перевірки поспіль - docker restart.
# Не лікує причину (зависання з'єднань з базою тощо), лише скорочує простій до ~6 хв. Журнал: /var/log/menus-watchdog.log
#   */2 * * * * /root/menus/ops/watchdog-web.sh
LOG=/var/log/menus-watchdog.log
STATE=/tmp/menus-watchdog
mkdir -p "$STATE"
pgrep -f deploy-web.sh >/dev/null && exit 0   # іде деплой - контейнери міняються, не втручаємось

for name in menus-web menus-web-a menus-web-b; do
  docker ps --format '{{.Names}}' | grep -qx "$name" || { rm -f "$STATE/$name"; continue; }
  port=$(docker port "$name" 5001/tcp 2>/dev/null | head -1 | sed 's/.*://')
  [ -z "$port" ] && continue
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "http://127.0.0.1:$port/uk" || true)
  case "$code" in
    200|301|302) rm -f "$STATE/$name" ;;
    *)
      fails=$(( $(cat "$STATE/$name" 2>/dev/null || echo 0) + 1 ))
      echo "$fails" > "$STATE/$name"
      echo "$(date '+%F %T') $name :$port відповів '$code' (раз поспіль: $fails)" >> "$LOG"
      if [ "$fails" -ge 3 ]; then
        echo "$(date '+%F %T') $name - перезапуск; останні помилки:" >> "$LOG"
        docker logs --since 10m "$name" 2>&1 | grep -v '^   at ' | grep -iE 'fail|error|exception' | tail -5 >> "$LOG"
        docker restart "$name" >> "$LOG" 2>&1
        rm -f "$STATE/$name"
      fi ;;
  esac
done
