# OS Packaging and Kiosk Startup

Packages for Not Another POS and fullscreen kiosk startup on the target operating systems listed in `docs/design.md`. None of them is released yet, and none is for real selling.

| Package | Files | Python it runs on | Installed to |
| --- | --- | --- | --- |
| Ubuntu 24.04 LTS `.deb` (amd64), self-contained | `debian/` | Its own Python 3.15 | `/opt/napos` |
| Arch Linux (x86_64) | `arch/PKGBUILD` | Arch's `python` | `/usr/lib/napos-runtime` |
| Fedora `.rpm` (x86_64) | `fedora/not-another-pos.spec` | Fedora's `python3` | `/usr/lib/napos-runtime` |
| Windows 10/11 installer (x64), per user | `windows/napos.iss` | Its own Python 3.15 | `%LOCALAPPDATA%\Programs\Not Another POS` |

All of them carry the runtime dependencies from `uv.lock`, checked against its hashes, and install `napos` or a shortcut for it. The optional agent connector (`napos-mcp`, the `agent` extra) and local web administration (`web` extra) are not packaged. The Arch and Fedora packages must be rebuilt after the distribution moves to a new Python minor version.

`pyproject.toml` is the single source of truth for the version. When cutting a release, update it, `pkgver` in the PKGBUILD, `Version` and `%changelog` in the spec, `debian/changelog`, and the version-specific entry in `CHANGE_DATES.md` (and `LICENSE` Change Date for a `BUSL-1.1` release cut).

## Building

The scripts in `ci/` are what CI runs. Each builds into `build/packages/`, needs [uv](https://docs.astral.sh/uv/) and the network, and is meant for a throwaway machine or container of the target system. The Linux scripts build the committed source (`HEAD`); the Windows script builds the files as they are in the checkout.

```bash
sh packaging/ci/build-deb.sh     # Ubuntu 24.04: git build-essential debhelper
sh packaging/ci/build-arch.sh    # Arch, as root (it adds a "builder" user for makepkg): git base-devel python-build python-hatchling python-pip
sh packaging/ci/build-rpm.sh     # Fedora: git rpm-build python3-devel python3-hatchling python3-pip systemd-rpm-macros
```

```powershell
./packaging/ci/build-windows.ps1   # Windows with Inno Setup 6, in PowerShell 7.4 or newer (not Windows PowerShell 5.1)
```

The Linux scripts fetch the wheels and, for the `.deb`, the Python first; `dpkg-buildpackage`, `makepkg` and `rpmbuild` then install them offline. The Windows script fetches from the network as it builds. The `ci/verify-*` scripts are for throwaway machines only: they add users and tools, or install and uninstall.

## What CI verifies

For each of the four packages, one job builds it and writes a `SHA256SUMS` file alongside the package; a second job downloads the artifact, verifies `SHA256SUMS`, installs the package on a fresh runner or container, and runs the installed program from outside the checkout; and on `main`, a third job publishes a GitHub build provenance attestation after the install job passes:

- The downloaded package matches `SHA256SUMS` before installation begins.
- The installed Python, `napos`, `sqlcipher3` and PySide6 are the packaged ones.
- The packaged driver reports a cipher version, opens a fixture with the right key, and refuses a schema read with a wrong key or with plain SQLite.
- The installed screens load, from bytecode the package already carried.
- The installed launcher (Linux) or Startup shortcut (Windows) opens the till's window in fullscreen trial mode, and the database it makes passes the same key checks.
- Linux: the X11 and Wayland window plugins find all their libraries, checked before any display server is installed, and installing does not enable the kiosk for every account (the `.deb` is the one that would).
- Windows: setup and uninstall refuse while the till is running, the kiosk supervisor restarts a killed till after 3 seconds and exits cleanly on a clean close, `napos.cmd` is registered on the user `PATH` for terminal commands such as `napos --restore`, setting up again without the kiosk box removes the Startup shortcut, and uninstalling removes the program, wrappers, shortcuts, and `PATH` entry while keeping the till's data.

## Verifying a downloaded package

Each CI package artifact includes a `SHA256SUMS` file. After unzipping the downloaded artifact:

- Linux:
  ```bash
  # Use the exact filename of the package you intend to install.
  package='your-package.deb'
  actual=$(sha256sum -- "$package") && test "$actual" = "$(cat SHA256SUMS)" && echo "Verified $package"
  ```
- Windows (PowerShell):
  ```powershell
  $ErrorActionPreference = 'Stop'
  $files = @(Get-ChildItem -File -Filter '*.exe')
  $lines = @(Get-Content -LiteralPath SHA256SUMS)
  if ($files.Count -ne 1 -or $lines.Count -ne 1) { throw 'Expected one installer and one checksum' }
  $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $files[0].FullName).Hash.ToLowerInvariant()
  if ($lines[0] -cne "$actual  $($files[0].Name)") { throw 'Installer or checksum mismatch' }
  "Verified $($files[0].Name)"
  ```

Packages built from `main` also publish a GitHub build provenance attestation, which can be verified with the GitHub CLI:

```bash
gh attestation verify <package-file> --repo mattmillartech/not-another-pos
```

## Still to check on a real machine

- Windows 10 and Windows 11 themselves (CI is Windows Server 2025), including a computer with no Visual C++ runtime installed, and the SmartScreen warning for the unsigned installer.
- Kiosk startup in a real desktop session after a reboot, including restart after a crash.
- Real touch, the on-screen text keyboard, Wayland, and screens and graphics drivers (CI uses software rendering on a virtual X server).
- Printer, drawer, scale and scanner.
- Speed on low-end hardware.
- Updating over an installed version, and rollback.

The packages are not signed.

## Installing and Kiosk Startup

### Linux (`systemd` user service)

Install with the distribution's package manager, for example `sudo apt-get install ./not-another-pos_0.0.2-1_amd64.deb`, `sudo pacman -U` or `sudo dnf install`. The `napos-kiosk.service` unit starts the till in fullscreen mode inside the graphical session of a dedicated unprivileged till user and restarts automatically on failure (`Restart=on-failure`).

1. From a graphical session, enable the unit as the till user:
   ```bash
   systemctl --user enable --now napos-kiosk.service
   ```
2. To override the default data directory (`%h/.local/share/napos/till`), create a drop-in override:
   ```bash
   systemctl --user edit napos-kiosk.service
   ```
   ```ini
   [Service]
   Environment="NAPOS_DATA_DIR=%h/path/to/your-till-folder"
   ```

### Windows 10/11

Run the installer as the till user. It installs to a fixed folder, and it and the uninstaller ask you to close a running till first. It adds a Start menu entry, registers `napos.cmd` on the user's `PATH` (for terminal commands such as `napos --restore`), and ticking "Start the till fullscreen when this account signs in" adds a Startup shortcut that launches the till under `napos-kiosk-watch.pyw` (which starts it again 3 seconds after a crash, but not after it is closed, nor after it exits with code 3, as it does when it could not start; after 5 starts in a row that each ended within a minute it gives up and says so). No separate Python is needed.

To run from source instead, `windows/install-kiosk.ps1` installs into a private virtual environment (it needs Python 3.12 or newer and `uv`, and verifies dependency wheels against `uv.lock`), and `windows/napos-kiosk-startup.cmd` is a Startup launcher for that environment. Do not use either alongside the installer.

## Security Rules

- Keep the till data directory inside the till user's private home/profile directory (`%h/.local/share/napos/till` on Linux, `%LOCALAPPDATA%\napos\till` on Windows).
- Never hardcode a database password, recovery key, or `till.key` path in any service unit, shortcut, or packaging file.
- Never copy `till.key` into database backups. See `docs/RUNBOOK.md` for recovery steps.
