# Starter Fedora RPM spec for not-another-pos.
# Keep Version aligned with pyproject.toml.
Name:           not-another-pos
Version:        0.0.1
Release:        1%{?dist}
Summary:        A free and open-source point of sale for small shops and market stalls
License:        GPL-3.0-or-later
URL:            https://github.com/mattmillartech/not-another-pos
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel >= 3.12
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-hatchling
BuildRequires:  systemd-rpm-macros

Requires:       python3 >= 3.12
Requires:       libglvnd-egl
Requires:       libglvnd-glx
Requires:       libxkbcommon
Requires:       libxkbcommon-x11
Requires:       fontconfig
Requires:       dbus-libs
Requires:       glib2
Requires:       libxcb
Requires:       xcb-util
Requires:       xcb-util-cursor
Requires:       xcb-util-image
Requires:       xcb-util-keysyms
Requires:       xcb-util-renderutil
Requires:       xcb-util-wm

%description
Native Qt 6 touch-screen point-of-sale application for small shops and market
stalls that runs offline with encrypted local storage and fullscreen kiosk
startup.

%prep
%autosetup -n %{name}-%{version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files napos
install -Dm644 packaging/linux/napos-kiosk.service %{buildroot}%{_userunitdir}/napos-kiosk.service

%files -f %{pyproject_files}
%license LICENSE
%doc README.md
%{_bindir}/napos
%{_bindir}/napos-gui
%{_userunitdir}/napos-kiosk.service

%changelog
* Sun Dec 27 2026 Not Another POS Maintainers <maintainers@example.invalid> - 0.0.1-1
- Starter RPM spec template with systemd user kiosk service
