#!/bin/sh
#
# One-off repair script, kept here for reference/reuse.
#
# Found while debugging an unrelated camera watchdog deploy that failed
# with "No space left on device" writing to /etc/init.d: this printer's
# bundled nginx.conf has `error_log off;` in six places. That is NOT a
# real nginx directive (only `access_log off;` is) -- nginx has nowhere
# else to put it, so it treats the literal word "off" as a filename and
# writes every proxy/upstream error to a file named "off" relative to
# its prefix, which resolves here to /usr/off. With no log rotation,
# that file had silently grown to ~267MB (of the tiny ~290MB /overlay
# root partition) over about a year of accumulated "connection refused"
# errors from nginx proxying a websocket it couldn't reach -- leaving
# /overlay at 100% full and failing ANY write to /etc, /root, etc.
#
# This script reclaims the space (truncates the log + has nginx reopen
# it via SIGUSR1) and fixes the config to the correct `error_log
# /dev/null;` syntax so it can't refill. Safe to re-run; it's idempotent.
set -e
echo "--- before ---"
df -h /overlay
ls -la /usr/off 2>&1 || true

echo "--- truncating /usr/off ---"
: > /usr/off

echo "--- telling nginx to reopen log files (USR1) ---"
NGINX_MASTER_PID=$(ps | grep "nginx: master" | grep -v grep | awk '{print $1}')
if [ -n "$NGINX_MASTER_PID" ]; then
  kill -USR1 "$NGINX_MASTER_PID"
  echo "sent USR1 to nginx master pid $NGINX_MASTER_PID"
else
  echo "could not find nginx master pid"
fi
sleep 1

echo "--- fixing nginx.conf (error_log off -> error_log /dev/null) ---"
cp /usr/data/nginx/nginx/nginx.conf /usr/data/nginx/nginx/nginx.conf.bak_before_errorlog_fix
sed -i 's#error_log off;#error_log /dev/null;#' /usr/data/nginx/nginx/nginx.conf
grep -n "error_log" /usr/data/nginx/nginx/nginx.conf

echo "--- testing new config ---"
/usr/data/nginx/sbin/nginx -t -c /usr/data/nginx/nginx/nginx.conf

echo "--- reloading nginx ---"
if [ -n "$NGINX_MASTER_PID" ]; then
  kill -HUP "$NGINX_MASTER_PID"
fi
sleep 1

echo "--- after ---"
df -h /overlay
ls -la /usr/off 2>&1 || true
ps | grep nginx | grep -v grep
echo "--- done ---"
