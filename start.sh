#!/bin/bash
# Starts the virtual screen and its viewer, then runs the command it was given.
set -e

# First pass, as root: set things up, then carry on as a normal user.
if [ "$(id -u)" = 0 ]; then
  mkdir -p /app/private/outlook /app/workspace
  chown -R agent:agent /app/private /app/workspace
  chmod 700 /app/private /app/private/outlook
  # The browser can answer your phone, but it can't open anything on your home
  # network itself, such as your router or other computers.
  for range in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10; do
    iptables -A OUTPUT -d "$range" -m conntrack --ctstate NEW -j REJECT || {
      echo "Couldn't block the browser from your home network, so it won't start."
      exit 1
    }
  done
  exec setpriv --reuid=agent --regid=agent --init-groups --inh-caps=-all --bounding-set=-all \
    env HOME=/home/agent "$0" "$@"
fi

# Keep the Outlook sign-in in private/, so it survives updates and restarts.
mkdir -p ~/.config
ln -sfn /app/private/outlook ~/.config/latest_outlook

if ! unshare --user --pid --fork true 2>/dev/null; then
  echo "The browser can't create its security sandbox on this server."
  echo "Check that compose.yaml still has the seccomp line. On Ubuntu 23.10 or newer, see the notes in compose.yaml."
  exit 1
fi

# A new viewer password every start. It only ever goes to you, inside the link.
SCREEN_PASSWORD=$(python3 -c 'import secrets, string; print("".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8)))')
export SCREEN_PASSWORD
export DISPLAY=:1
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1
(umask 077; echo "$SCREEN_PASSWORD" | tigervncpasswd -f > /tmp/screen-password)

# Tall, so it fits a phone held upright.
Xvnc :1 -geometry 1024x1366 -depth 24 -localhost -AlwaysShared \
  -SecurityTypes VncAuth -PasswordFile /tmp/screen-password > /tmp/screen.log 2>&1 &
for _ in $(seq 50); do [ -S /tmp/.X11-unix/X1 ] && break; sleep 0.1; done
[ -S /tmp/.X11-unix/X1 ] || { echo "The virtual screen didn't start:"; cat /tmp/screen.log; exit 1; }
env -u SCREEN_PASSWORD openbox > /dev/null 2>&1 &
env -u SCREEN_PASSWORD websockify --web /usr/share/novnc 6080 localhost:5901 > /tmp/viewer.log 2>&1 &

exec "$@"
