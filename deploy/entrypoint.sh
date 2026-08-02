#!/bin/sh
# Container entrypoint: provide a virtual X display for the headed
# ReserveAmerica / native-Chrome flows, then exec the API so its logs stream
# to Docker and it receives signals as PID 1.
#
# Xvfb is started directly (not via xvfb-run, which is unreliable in
# containers: it races on --auto-servernum and redirects the child's output
# away from the Docker log stream). If Xvfb cannot start, the app still runs
# headless — only the optional headed browser handoff is affected.
set -e

# Fail closed: a publicly reachable origin (Tailscale Funnel *.ts.net or any
# https:// base URL) must never be served without the dashboard password,
# because a blank password also disables the auth check on the /vnc bridge
# that carries raw keyboard/mouse into browsers logged into the owner's
# provider accounts.
case "${DASHBOARD_BASE_URL:-}" in
    https://*|*.ts.net*)
        if [ -z "${DASHBOARD_PASSWORD:-}" ]; then
            echo "entrypoint: REFUSING TO START — DASHBOARD_BASE_URL is a public origin (${DASHBOARD_BASE_URL}) but DASHBOARD_PASSWORD is empty. Set DASHBOARD_PASSWORD in .env." >&2
            exit 78
        fi
        ;;
esac

DISPLAY_NUM="${DISPLAY_NUM:-99}"
export DISPLAY=":${DISPLAY_NUM}"

XVFB_SCREEN="${XVFB_SCREEN:-1280x800x24}"

start_xvfb() {
    # 1280x800 keeps provider pages fully usable while scaling far better to
    # phone screens in the live view (and smaller frames stream faster).
    Xvfb "${DISPLAY}" -screen 0 "${XVFB_SCREEN}" -nolisten tcp \
        >/tmp/xvfb.log 2>&1 &
    # Wait for the X socket to actually accept connections; a bare "process
    # is alive" check races with clients on a loaded NAS.
    i=0
    while [ "$i" -lt 40 ]; do
        if [ -e "/tmp/.X11-unix/X${DISPLAY_NUM}" ]; then
            return 0
        fi
        i=$((i + 1))
        sleep 0.25
    done
    return 1
}

start_x11vnc() {
    # x11vnc binds loopback only and runs without a VNC password: the ONLY
    # external route is the app's /vnc/websockify bridge, which requires the
    # same signed dashboard login cookie as the rest of the UI.
    # `|| true` because a VNC failure must never prevent the watcher from
    # running (errexit is active).
    # -xrandr resize lets the noVNC client ask the X server to match the
    # phone's viewport (resize=remote), giving 1:1 tap mapping instead of a
    # scaled-down desktop where taps land off-target.
    x11vnc -display "${DISPLAY}" -nopw -rfbport 5900 \
        -localhost -forever -shared -xrandr resize \
        -bg -quiet -o /tmp/x11vnc.log || true
}

if command -v Xvfb >/dev/null 2>&1; then
    if start_xvfb; then
        [ -n "${VNC_DISABLED:-}" ] || start_x11vnc
        echo "entrypoint: display ${DISPLAY} ready (live view on loopback :5900)"

        # Supervisor: Xvfb or x11vnc dying mid-run would silently break every
        # headed provider flow and the owner's live view while the container
        # still looks healthy. Respawn them instead.
        (
            while true; do
                sleep 30
                if ! pgrep -f "Xvfb ${DISPLAY}" >/dev/null 2>&1; then
                    echo "entrypoint: Xvfb died — restarting display" >&2
                    if start_xvfb; then
                        [ -n "${VNC_DISABLED:-}" ] || start_x11vnc
                    fi
                    continue
                fi
                if [ -z "${VNC_DISABLED:-}" ] \
                    && command -v x11vnc >/dev/null 2>&1 \
                    && ! pgrep -x x11vnc >/dev/null 2>&1; then
                    echo "entrypoint: x11vnc died — restarting live view" >&2
                    start_x11vnc
                fi
            done
        ) &
    else
        echo "entrypoint: Xvfb failed to start; continuing headless" >&2
        unset DISPLAY
    fi
else
    echo "entrypoint: Xvfb not installed; continuing headless" >&2
    unset DISPLAY
fi

exec "$@"
