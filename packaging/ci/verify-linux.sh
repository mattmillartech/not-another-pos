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
cp "$here/check_installed.py" "$work/"
cd "$work"
useradd -m tilltest
as_till() { runuser -u tilltest -- "$@"; }
as_till_clean_timeout() {
    limit="$1"
    shift
    timeout -k 10 "$limit" runuser -u tilltest -- env \
        -u QT_PLUGIN_PATH \
        -u QML_IMPORT_PATH \
        -u QML2_IMPORT_PATH \
        -u QT_QPA_PLATFORM_PLUGIN_PATH \
        -u QT_QPA_PLATFORMTHEME \
        -u QT_STYLE_OVERRIDE \
        -u QT_IM_MODULE \
        -u QT_LOGGING_RULES \
        -u QML_DISK_CACHE_PATH \
        -u LD_LIBRARY_PATH \
        -u LD_PRELOAD \
        -u PYTHONPATH \
        -u PYTHONHOME \
        -u PYTHONUSERBASE \
        "$@"
}
assert_no_system_qt_packages() {
    phase="$1"
    qt_pkgs=""
    case "$format" in
        deb)
            qt_pkgs=$(dpkg-query -W -f='${Package}\n' 2>/dev/null | grep -iE '^libqt[56]|^qt[56]-|^python.*pyside' || true)
            ;;
        arch)
            qt_pkgs=$(pacman -Qq 2>/dev/null | grep -iE '^qt[56]-|^pyside' || true)
            ;;
        fedora)
            qt_pkgs=$(rpm -qa --qf '%{NAME}\n' 2>/dev/null | grep -iE '^qt[56]-|^python.*pyside' || true)
            ;;
    esac
    if [ -n "$qt_pkgs" ]; then
        echo "FAILED: system Qt packages present ($phase): $qt_pkgs" >&2
        exit 1
    fi
    echo "ok: zero system Qt packages installed ($phase)"
}
run_check_installed() {
    case "$format" in
        deb)
            as_till_clean_timeout 90 QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software \
                "$python_bin" -I "$work/check_installed.py" "$prefix" "$@"
            ;;
        arch | fedora)
            as_till_clean_timeout 90 QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software \
                "$python_bin" -I -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")' \
                "$prefix" "$work/check_installed.py" "$prefix" "$@"
            ;;
    esac
}
run_trace_verify() {
    backend="$1"
    cache_mode="$2"
    expected_plugin="$3"
    shift 3
    case "$format" in
        deb)
            as_till_clean_timeout 90 "$@" "$python_bin" -I "$work/check_installed.py" "$prefix" \
                trace-verify --backend "$backend" --cache-mode "$cache_mode" --expected-plugin "$expected_plugin"
            ;;
        arch | fedora)
            as_till_clean_timeout 90 "$@" "$python_bin" -I -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")' \
                "$prefix" "$work/check_installed.py" "$prefix" \
                trace-verify --backend "$backend" --cache-mode "$cache_mode" --expected-plugin "$expected_plugin"
            ;;
    esac
}

assert_no_system_qt_packages "after package install"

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

test -f "$prefix/LICENSE"
as_till test -r "$prefix/LICENSE"
grep -Fq 'Business Source License 1.1' "$prefix/LICENSE"
grep -Fq 'Matt Millar, carrying on business as Matt Millar Technology Solutions' "$prefix/LICENSE"
grep -Fq 'GNU General Public License v3.0 or later (GPL-3.0-or-later)' "$prefix/LICENSE"
test -f "$prefix/SBOM.json"
test -f "$prefix/THIRD_PARTY_NOTICES.txt"
as_till test -r "$prefix/SBOM.json"
as_till test -r "$prefix/THIRD_PARTY_NOTICES.txt"
for lic_name in \
    GPL-3.0-only.txt \
    LGPL-3.0-only.txt \
    Apache-2.0.txt \
    BSD-3-Clause-pyserial.txt \
    BSD-3-Clause-SQLCipher.txt; do
    test -f "$prefix/licenses/$lic_name"
    as_till test -r "$prefix/licenses/$lic_name"
done
if [ "$format" = "deb" ]; then
    test -f "$prefix/CHANGE_DATES.md"
    as_till test -r "$prefix/CHANGE_DATES.md"
    test -f /usr/share/doc/not-another-pos/copyright
    grep -Fq 'License: BUSL-1.1' /usr/share/doc/not-another-pos/copyright
    grep -Fq 'Matt Millar, carrying on business as Matt Millar Technology Solutions' /usr/share/doc/not-another-pos/copyright
fi
if [ "$format" = "arch" ] || [ "$format" = "fedora" ]; then
    test -f /usr/share/licenses/not-another-pos/LICENSE
    as_till test -r /usr/share/licenses/not-another-pos/LICENSE
    "$python_bin" -I -c 'import pathlib, sys; sys.exit(0 if pathlib.Path(sys.argv[1]).read_bytes() == pathlib.Path(sys.argv[2]).read_bytes() else 1)' \
        "$prefix/LICENSE" \
        /usr/share/licenses/not-another-pos/LICENSE
fi
if [ "$format" = "arch" ]; then
    test -f /usr/share/licenses/not-another-pos/SBOM.json
    test -f /usr/share/licenses/not-another-pos/THIRD_PARTY_NOTICES.txt
    for lic_name in \
        GPL-3.0-only.txt \
        LGPL-3.0-only.txt \
        Apache-2.0.txt \
        BSD-3-Clause-pyserial.txt \
        BSD-3-Clause-SQLCipher.txt; do
        test -f "/usr/share/licenses/not-another-pos/licenses/$lic_name"
        "$python_bin" -I -c 'import pathlib, sys; sys.exit(0 if pathlib.Path(sys.argv[1]).read_bytes() == pathlib.Path(sys.argv[2]).read_bytes() else 1)' \
            "$prefix/licenses/$lic_name" \
            "/usr/share/licenses/not-another-pos/licenses/$lic_name"
    done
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
run_trace_verify offscreen normal libqoffscreen.so
run_trace_verify offscreen cold libqoffscreen.so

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
    deb) DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends xvfb xauth xdotool ;;
    arch) pacman -S --noconfirm --needed xorg-server-xvfb xorg-xauth xdotool ;;
    fedora) sh "$here/install-rpm.sh" xorg-x11-server-Xvfb xorg-x11-xauth xdotool ;;
esac
assert_no_system_qt_packages "after Xvfb install"

# Start the installed launcher as the kiosk unit does, on a real X server, wait for the
# till's own window, and verify /proc/<pid>/maps has libqxcb.so strictly inside the prefix.
cat > "$work/start-x11.sh" <<'START'
#!/bin/sh
set -eu
till_dir="$1"
log_file="$2"
prefix_dir="$3"
/usr/bin/napos --trial "$till_dir" --fullscreen </dev/null >"$log_file" 2>&1 &
till_pid=$!
trap 'kill "$till_pid" 2>/dev/null || true; sleep 1; kill -9 "$till_pid" 2>/dev/null || true' EXIT
fail() {
    echo "FAILED: $1" >&2
    tail -n 80 "$log_file" >&2 || true
    exit 1
}
used=
tries=0
# rule20-signal: ends on the till's window, its error dialog, the process exiting, the
# process using no CPU between two looks, or after 8 polls (80 s).
until xdotool search --name '^Not Another POS \(trial\)$' >/dev/null; do
    if xdotool search --name '^Not Another POS$' >/dev/null; then fail "the till showed an error dialog"; fi
    kill -0 "$till_pid" 2>/dev/null || fail "the till exited before opening its window"
    now=$(awk '{print $14 + $15}' "/proc/$till_pid/stat")
    test "$now" != "$used" || fail "the till stopped working without opening its window"
    used=$now
    tries=$((tries + 1))
    test "$tries" -lt 8 || fail "timed out waiting for the till window on X11"
    # Ten seconds: several times the whole start of the installed screens, measured at about
    # 2 s offscreen, so a till that is still loading has always used more CPU time.
    sleep 10
done
kill -0 "$till_pid" || fail "the till exited after opening its window"
maps_out=$(awk '{print $6}' "/proc/$till_pid/maps" 2>/dev/null | grep '^/' | sort -u || true)
if ! printf '%s\n' "$maps_out" | grep -Fq "$prefix_dir/" || ! printf '%s\n' "$maps_out" | grep -Fq "/libqxcb.so"; then
    fail "expected libqxcb.so from $prefix_dir not mapped in /proc/$till_pid/maps"
fi
outside=$(printf '%s\n' "$maps_out" | grep -iE 'libqt[56]|libpyside6|libshiboken6|/pyside6/|/shiboken6/|/qt[56]/' | grep -Fv "$prefix_dir/" || true)
if [ -n "$outside" ]; then
    echo "FAILED: system Qt libraries mapped outside $prefix_dir:" >&2
    printf '%s\n' "$outside" >&2
    exit 1
fi
echo "ok: the installed till opened its window on X11 ($till_dir) with libqxcb.so strictly inside $prefix_dir"
START
chmod 755 "$work/start-x11.sh"

# The X server runs as the till user and cannot make its socket folder itself.
install -d -m 1777 /tmp/.X11-unix
home=$(getent passwd tilltest | cut -d: -f6)

# 1. X11 (xcb) traced workflow qualification (normal + cold/cache-disabled QML).
cat > "$work/run-xcb-trace.sh" <<'XCBTRACE'
#!/bin/sh
set -eu
python_bin="$1"
check_script="$2"
prefix="$3"
format="$4"
cache_mode="$5"
case "$format" in
    deb)
        exec "$python_bin" -I "$check_script" "$prefix" \
            trace-verify --backend xcb --cache-mode "$cache_mode" --expected-plugin libqxcb.so
        ;;
    arch | fedora)
        exec "$python_bin" -I -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")' \
            "$prefix" "$check_script" "$prefix" \
            trace-verify --backend xcb --cache-mode "$cache_mode" --expected-plugin libqxcb.so
        ;;
esac
XCBTRACE
chmod 755 "$work/run-xcb-trace.sh"

as_till_clean_timeout 90 xvfb-run -a "$work/run-xcb-trace.sh" "$python_bin" "$work/check_installed.py" "$prefix" "$format" normal
as_till_clean_timeout 90 xvfb-run -a "$work/run-xcb-trace.sh" "$python_bin" "$work/check_installed.py" "$prefix" "$format" cold

# 2. Real installed /usr/bin/napos startup on X11 (normal + cold QML cache) with /proc/<pid>/maps validation.
as_till_clean_timeout 100 QT_QPA_PLATFORM=xcb QT_QUICK_BACKEND=software \
    xvfb-run -a "$work/start-x11.sh" "$home/till" "$home/napos.log" "$prefix"
if grep -E 'Traceback|\.qml:[0-9]+' "$home/napos.log"; then
    echo "The installed till reported errors on X11 (normal)" >&2
    exit 1
fi

as_till_clean_timeout 100 QT_QPA_PLATFORM=xcb QT_QUICK_BACKEND=software \
    QML_DISABLE_DISK_CACHE=1 XDG_CACHE_HOME="$home/cold-cache-xcb" \
    xvfb-run -a "$work/start-x11.sh" "$home/till-cold-xcb" "$home/napos-cold-xcb.log" "$prefix"
if grep -E 'Traceback|\.qml:[0-9]+' "$home/napos-cold-xcb.log"; then
    echo "The installed till reported errors on X11 (cold QML cache)" >&2
    exit 1
fi

run_check_installed till "$home/till"
run_check_installed till "$home/till-cold-xcb"

# 3. Actual Linux Wayland qualification using headless Weston (pure C compositor, zero system Qt).
case "$format" in
    deb) DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends weston ;;
    arch) pacman -S --noconfirm --needed weston ;;
    fedora) sh "$here/install-rpm.sh" --setopt=install_weak_deps=False weston ;;
esac
assert_no_system_qt_packages "after Weston install"

xdg_runtime="$work/xdg-runtime"
till_group=$(id -gn tilltest)
install -d -m 700 -o tilltest -g "$till_group" "$xdg_runtime"

# Run the headless Weston compositor and all Wayland checks inside a single foreground tilltest
# script (avoiding backgrounded runuser PAM sessions) with an outer hard timeout.
cat > "$work/run-wayland-suite.sh" <<'WLSUITE'
#!/bin/sh
set -eu
python_bin="$1"
check_script="$2"
prefix="$3"
format="$4"
home_dir="$5"

weston_log="$home_dir/weston.log"
weston --no-config --backend=headless --socket=wayland-napos --idle-time=0 --width=1280 --height=800 \
    </dev/null >"$weston_log" 2>&1 &
weston_pid=$!
till_pid=""

cleanup() {
    if [ -n "$till_pid" ]; then
        kill "$till_pid" 2>/dev/null || true
        sleep 1
        kill -9 "$till_pid" 2>/dev/null || true
    fi
    kill "$weston_pid" 2>/dev/null || true
    sleep 1
    kill -9 "$weston_pid" 2>/dev/null || true
}
trap cleanup EXIT

waited=0
until [ -S "$XDG_RUNTIME_DIR/wayland-napos" ]; do
    if ! kill -0 "$weston_pid" 2>/dev/null; then
        echo "FAILED: headless weston exited before creating Wayland socket:" >&2
        cat "$weston_log" >&2 || true
        exit 1
    fi
    waited=$((waited + 1))
    if [ "$waited" -ge 30 ]; then
        echo "FAILED: timed out waiting for headless weston socket:" >&2
        cat "$weston_log" >&2 || true
        exit 1
    fi
    sleep 0.5
done
echo "ok: headless weston Wayland compositor ready at $XDG_RUNTIME_DIR/wayland-napos"

export WAYLAND_DISPLAY=wayland-napos

run_wl_trace() {
    cache_mode="$1"
    case "$format" in
        deb)
            timeout -k 10 90 "$python_bin" -I "$check_script" "$prefix" \
                trace-verify --backend wayland --cache-mode "$cache_mode" --expected-plugin libqwayland.so
            ;;
        arch | fedora)
            timeout -k 10 90 "$python_bin" -I -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")' \
                "$prefix" "$check_script" "$prefix" \
                trace-verify --backend wayland --cache-mode "$cache_mode" --expected-plugin libqwayland.so
            ;;
    esac
}

# Wayland traced workflow qualification (normal + cold/cache-disabled QML).
run_wl_trace normal
run_wl_trace cold

# Real installed /usr/bin/napos cold-cache startup on Wayland with /proc/<pid>/maps validation.
log_file="$home_dir/napos-wayland.log"
till_dir="$home_dir/till-wayland"
QT_QPA_PLATFORM=wayland QT_QUICK_BACKEND=software \
    QML_DISABLE_DISK_CACHE=1 \
    XDG_CACHE_HOME="$home_dir/cold-cache-wayland" \
    /usr/bin/napos --trial "$till_dir" </dev/null >"$log_file" 2>&1 &
till_pid=$!

waited=0
started=0
while [ "$waited" -lt 60 ]; do
    if ! kill -0 "$till_pid" 2>/dev/null; then
        echo "FAILED: installed till exited early on Wayland" >&2
        tail -n 80 "$log_file" >&2 || true
        exit 1
    fi
    if [ -f "$till_dir/till.db" ] && grep -Fq "/libqwayland.so" "/proc/$till_pid/maps" 2>/dev/null; then
        sleep 2
        kill -0 "$till_pid" 2>/dev/null || {
            echo "FAILED: installed till exited right after Wayland load" >&2
            tail -n 80 "$log_file" >&2 || true
            exit 1
        }
        maps_out=$(awk '{print $6}' "/proc/$till_pid/maps" 2>/dev/null | grep '^/' | sort -u || true)
        if ! printf '%s\n' "$maps_out" | grep -Fq "$prefix/" || ! printf '%s\n' "$maps_out" | grep -Fq "/libqwayland.so"; then
            echo "FAILED: libqwayland.so from $prefix not mapped in /proc/$till_pid/maps" >&2
            exit 1
        fi
        outside=$(printf '%s\n' "$maps_out" | grep -iE 'libqt[56]|libpyside6|libshiboken6|/pyside6/|/shiboken6/|/qt[56]/' | grep -Fv "$prefix/" || true)
        if [ -n "$outside" ]; then
            echo "FAILED: system Qt libraries mapped outside $prefix on Wayland:" >&2
            printf '%s\n' "$outside" >&2
            exit 1
        fi
        echo "ok: the installed till started cleanly on Wayland ($till_dir) with libqwayland.so strictly inside $prefix"
        started=1
        break
    fi
    waited=$((waited + 1))
    sleep 0.5
done
if [ "$started" -ne 1 ]; then
    echo "FAILED: timed out waiting for Wayland startup and libqwayland.so mapping" >&2
    tail -n 80 "$log_file" >&2 || true
    exit 1
fi
WLSUITE
chmod 755 "$work/run-wayland-suite.sh"

as_till_clean_timeout 240 XDG_RUNTIME_DIR="$xdg_runtime" \
    "$work/run-wayland-suite.sh" "$python_bin" "$work/check_installed.py" "$prefix" "$format" "$home"

if grep -E 'Traceback|\.qml:[0-9]+' "$home/napos-wayland.log"; then
    echo "The installed till reported errors on Wayland" >&2
    exit 1
fi
run_check_installed till "$home/till-wayland"

echo "ok: $format package verified across offscreen, X11 (xcb), and Wayland (wayland) with zero system Qt fallback"
