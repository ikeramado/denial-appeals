#!/bin/sh
# Starts the app with Docker and opens it in the browser. Run it from this folder: sh start.sh
case "$0" in
  */*) cd "${0%/*}" || exit 1 ;;
esac
# Another port, when 8000 is taken: APP_PORT=8010 sh start.sh
APP_PORT=${APP_PORT:-8000}
case "$APP_PORT" in
  '' | 0* | *[!0-9]* | ??????*)
    echo "APP_PORT must be a number from 1 to 65535, for example 8010. It is not: nothing was started."
    exit 1
    ;;
esac
if [ "$APP_PORT" -gt 65535 ]; then
  echo "APP_PORT must be a number from 1 to 65535, for example 8010. It is not: nothing was started."
  exit 1
fi
export APP_PORT
URL="http://127.0.0.1:8000"
if [ "$APP_PORT" != 8000 ]; then
  URL="http://127.0.0.1:$APP_PORT"
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed. Install Docker Desktop from https://www.docker.com/products/docker-desktop/ and run this file again."
  exit 1
fi

# The app runs inside the container as the user who runs this file, so it can write to the data
# folder without opening it to anyone else. A missing folder is made private (mode 700); an
# existing one is left as it is.
APP_UID=$(id -u)
APP_GID=$(id -g)
export APP_UID APP_GID
if [ ! -d denial-appeals-data ]; then
  mkdir -m 700 denial-appeals-data || exit 1
fi

if ! docker compose up -d --build; then
  if ! docker info >/dev/null 2>&1; then
    echo "Docker is not running. Open Docker Desktop, wait until it says it is running, and run this file again."
  else
    echo "The app did not start. Check that Docker is running and that port $APP_PORT is not used by another program. Your data in the denial-appeals-data folder was not changed."
  fi
  exit 1
fi

answers() {
  if command -v curl >/dev/null 2>&1; then
    curl -fs --max-time 5 -o /dev/null "$URL"
  else
    wget -q -T 5 -O /dev/null "$URL"
  fi
}

open_browser() {
  # On Linux, "open" can be another program (openvt), so a Mac uses it first and Linux last.
  if [ "$(uname -s 2>/dev/null)" = "Darwin" ] && command -v open >/dev/null 2>&1; then
    open "$URL" && return 0
  fi
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" && return 0
  fi
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 && return 0
  fi
  echo "Open $URL in your browser."
}

echo "Waiting for the app at $URL (at most 120 seconds)..."
WAITED=0
while [ "$WAITED" -lt 120 ]; do
  if answers; then
    echo "The app is ready at $URL"
    open_browser
    exit 0
  fi
  sleep 2
  WAITED=$((WAITED + 2))
done

echo "The app did not answer in 120 seconds. Check that Docker Desktop is running, that port $APP_PORT is not used by another program, and run: docker compose logs app"
exit 1
