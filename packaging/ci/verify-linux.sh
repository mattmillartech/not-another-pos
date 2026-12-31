#!/bin/sh
# Verify an installed Linux package. Run as root on a clean system that has had nothing
# added but the package: this script adds a display server only after the library checks.
#
#   verify-linux.sh deb|arch|fedora
set -eu

format="$1"
here=$(cd "$(dirname "$0")" && pwd)
case "$format" in
    deb)
        prefix=/opt/napos
        python_bin=/opt/napos/python/bin/python3
        ;;
    arch | fedora)
        prefix=/usr/lib/napos-runtime
        python_bin=/usr/bin/python3
        ;;
    *)
        echo "unknown format: $format" >&2
        exit 2
        ;;
esac

# Away from the checkout, with a copy of the check an unprivileged user can read.
work=$(mktemp -d)
chmod 755 "$work"
cp "$here/check_installed.py" "$here/../runtime_compliance.py" "$work/"
cd "$work"
useradd -m tilltest
as_till() { runuser -u tilltest -- "$@"; }
run_check_installed() {
    case "$format" in
        deb)
            as_till env QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software \
                "$python_bin" -I "$work/check_installed.py" "$prefix" "$@"
            ;;
        arch | fedora)
            as_till env QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software \
                "$python_bin" -I -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")' \
                "$prefix" "$work/check_installed.py" "$prefix" "$@"
            ;;
    esac
}

test -x /usr/bin/napos
test -x /usr/bin/napos-gui
test ! -e /usr/bin/napos-mcp
test -f /usr/lib/systemd/user/napos-kiosk.service
# Installing must not start the till for every account.
test ! -L /etc/systemd/user/graphical-session.target.wants/napos-kiosk.service
desktop_entry=/usr/share/applications/napos.desktop
test -f "$desktop_entry"
test -r "$desktop_entry"
test ! -x "$desktop_entry"
test "$(stat -c '%a' "$desktop_entry")" = "644"
as_till test -r "$desktop_entry"
grep -Fqx '[Desktop Entry]' "$desktop_entry"
grep -Fqx 'Type=Application' "$desktop_entry"
grep -Fqx 'Version=1.0' "$desktop_entry"
grep -Fqx 'Name=Not Another POS' "$desktop_entry"
grep -Fqx 'TryExec=/usr/bin/napos-gui' "$desktop_entry"
grep -Fqx 'Terminal=false' "$desktop_entry"
grep -Fqx 'StartupNotify=true' "$desktop_entry"
grep -Fqx 'Categories=Office;Finance;' "$desktop_entry"
grep -Fq '/usr/bin/napos-gui --trial' "$desktop_entry"
as_till /usr/bin/napos --help

test -f "$prefix/SBOM.json"
test -f "$prefix/THIRD_PARTY_NOTICES.txt"
as_till test -r "$prefix/SBOM.json"
as_till test -r "$prefix/THIRD_PARTY_NOTICES.txt"
if [ "$format" = "arch" ]; then
    test -f /usr/share/licenses/not-another-pos/SBOM.json
    test -f /usr/share/licenses/not-another-pos/THIRD_PARTY_NOTICES.txt
fi

# Launchers must ignore user site-packages (PYTHONUSERBASE) and PYTHONPATH.
poison="$work/poison"
user_site=$(PYTHONUSERBASE="$poison/userbase" "$python_bin" -c 'import site; print(site.getusersitepackages())')
mkdir -p "$user_site" "$poison/pythonpath/napos"
cat > "$user_site/usercustomize.py" <<'POISON'
raise SystemExit("FAILED: launcher loaded usercustomize.py from PYTHONUSERBASE")
POISON
cat > "$poison/pythonpath/napos/__init__.py" <<'POISON'
raise SystemExit("FAILED: launcher imported napos from PYTHONPATH")
POISON
cat > "$poison/pythonpath/napos/__main__.py" <<'POISON'
raise SystemExit("FAILED: launcher executed napos.__main__ from PYTHONPATH")
POISON
chmod -R a+rX "$poison"
for launcher in /usr/bin/napos /usr/bin/napos-gui; do
    as_till env PYTHONUSERBASE="$poison/userbase" PYTHONPATH="$poison/pythonpath" "$launcher" --help >/dev/null
done

run_check_installed driver

# The window system plugins are what a till uses, and offscreen never loads them.
for spec in \
    'platforms:libqxcb.so' \
    'platforms:libqwayland.so' \
    'wayland-graphics-integration-client:libqt-plugin-wayland-egl.so'; do
    subdir=${spec%%:*}
    name=${spec#*:}
    plugin=$(find "$prefix" -name "$name" -path "*/$subdir/*")
    test -f "$plugin"
    libraries=$(ldd "$plugin")
    printf '%s:\n%s\n' "$plugin" "$libraries"
    case "$libraries" in
        *"not found"*)
            echo "The package does not depend on everything $plugin needs" >&2
            exit 1
            ;;
    esac
done

case "$format" in
    deb) apt-get install -y --no-install-recommends xvfb xauth xdotool ;;
    arch) pacman -S --noconfirm --needed xorg-server-xvfb xorg-xauth xdotool ;;
    fedora) sh "$here/install-rpm.sh" xorg-x11-server-Xvfb xorg-x11-xauth xdotool ;;
esac

# Start the installed launcher as the kiosk unit does, on a real X server, and wait for the
# till's own window.
cat > "$work/start.sh" <<'START'
#!/bin/sh
set -eu
/usr/bin/napos --trial "$HOME/till" --fullscreen >"$HOME/napos.log" 2>&1 &
till_pid=$!
trap 'kill "$till_pid" 2>/dev/null || true; wait "$till_pid" 2>/dev/null || true; cat "$HOME/napos.log"' EXIT
fail() {
    echo "FAILED: $1" >&2
    exit 1
}
used=
# rule20-signal: ends on the till's window, its error dialog, the process exiting, or the
# process using no CPU between two looks while no window has appeared.
until xdotool search --name '^Not Another POS \(trial\)$' >/dev/null; do
    if xdotool search --name '^Not Another POS$' >/dev/null; then fail "the till showed an error dialog"; fi
    kill -0 "$till_pid" 2>/dev/null || fail "the till exited before opening its window"
    now=$(awk '{print $14 + $15}' "/proc/$till_pid/stat")
    test "$now" != "$used" || fail "the till stopped working without opening its window"
    used=$now
    # Ten seconds: several times the whole start of the installed screens, measured at about
    # 2 s offscreen, so a till that is still loading has always used more CPU time.
    sleep 10
done
kill -0 "$till_pid" || fail "the till exited after opening its window"
echo "ok: the installed till opened its window"
START
chmod 755 "$work/start.sh"
# The X server runs as the till user and cannot make its socket folder itself.
install -d -m 1777 /tmp/.X11-unix
as_till env QT_QUICK_BACKEND=software xvfb-run -a "$work/start.sh"

home=$(getent passwd tilltest | cut -d: -f6)
if grep -E 'Traceback|\.qml:[0-9]+' "$home/napos.log"; then
    echo "The installed till reported errors" >&2
    exit 1
fi
run_check_installed till "$home/till"
echo "ok: $format package verified"
