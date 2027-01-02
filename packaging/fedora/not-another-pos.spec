# Fedora RPM spec for not-another-pos. It runs on Fedora's own Python.
# Keep Version aligned with pyproject.toml.
Name:           not-another-pos
Version:        0.0.2
Release:        1%{?dist}
Summary:        A source-available, offline-first point of sale for small shops and market stalls
License:        BUSL-1.1
URL:            https://github.com/mattmillartech/not-another-pos
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  python3-devel >= 3.12
BuildRequires:  python3-hatchling
BuildRequires:  python3-pip
BuildRequires:  systemd-rpm-macros

# The locked wheels ship as their publishers built them: no stripping, no debug
# package, no rewriting of their scripts or library paths.
%global debug_package %{nil}
%global __os_install_post %{nil}
%global _build_id_links none
%undefine __brp_mangle_shebangs
%undefine __brp_check_rpaths

# The locked wheels live on the launcher's private Python path.
%global __provides_exclude_from ^/usr/lib/napos-runtime/.*
%global __requires_exclude_from ^/usr/lib/napos-runtime/.*
Requires:       python(abi) = %{python3_version}
Requires:       libstdc++
Requires:       zlib-ng-compat
Requires:       libzstd
Requires:       libbrotli
Requires:       krb5-libs
Requires:       libglvnd-egl
Requires:       libglvnd-glx
Requires:       libxkbcommon
Requires:       libxkbcommon-x11
Requires:       fontconfig
Requires:       dejavu-sans-mono-fonts
Requires:       freetype
Requires:       dbus-libs
Requires:       glib2
Requires:       libSM
Requires:       libICE
Requires:       libX11
Requires:       libX11-xcb
Requires:       libxcb
Requires:       xcb-util
Requires:       xcb-util-cursor
Requires:       xcb-util-image
Requires:       xcb-util-keysyms
Requires:       xcb-util-renderutil
Requires:       xcb-util-wm
Requires:       libwayland-client
Requires:       libwayland-cursor
Requires:       libwayland-egl

%description
Native Qt 6 touch-screen point-of-sale application for small shops and market
stalls that runs offline with encrypted local storage and fullscreen kiosk
startup.

%prep
%autosetup -n %{name}-%{version}

%build
%{__python3} -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir dist .

%install
sh packaging/linux/install-runtime.sh %{__python3} %{buildroot} packaging/wheelhouse dist/*.whl fedora
install -Dm644 packaging/linux/napos-kiosk.service %{buildroot}%{_userunitdir}/napos-kiosk.service
install -Dm644 packaging/linux/napos.desktop %{buildroot}%{_datadir}/applications/napos.desktop

%files
%license LICENSE packaging/licenses/GPL-3.0-only.txt packaging/licenses/LGPL-3.0-only.txt packaging/licenses/Apache-2.0.txt packaging/licenses/BSD-3-Clause-pyserial.txt packaging/licenses/BSD-3-Clause-SQLCipher.txt
%doc README.md CHANGE_DATES.md packaging/THIRD_PARTY_COMPLIANCE.md
%dir /usr/lib/napos-runtime
/usr/lib/napos-runtime/*
%{_bindir}/napos
%{_bindir}/napos-gui
%{_userunitdir}/napos-kiosk.service
%{_datadir}/applications/napos.desktop

%changelog
* Fri Jan 01 2027 Not Another POS Maintainers <maintainers@example.invalid> - 0.0.2-1
- Transition application license to BUSL-1.1 (source-available, converting to GPL-3.0-or-later on Change Date)

* Sun Dec 27 2026 Not Another POS Maintainers <maintainers@example.invalid> - 0.0.1-1
- RPM with a private locked runtime and a systemd user kiosk service
