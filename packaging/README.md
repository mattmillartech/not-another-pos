# OS Packaging and Kiosk Startup Templates

Minimal, documented starter templates for packaging Not Another POS and auto-starting it in fullscreen kiosk mode on the four target operating systems listed in `docs/design.md`:

- **Ubuntu 24.04 LTS (`.deb`)**: `packaging/debian/` (`control`, `rules`, `napos-kiosk.service`)
- **Arch Linux (`PKGBUILD`)**: `packaging/arch/PKGBUILD`
- **Fedora (`.rpm`)**: `packaging/fedora/not-another-pos.spec`
- **Windows 10/11**: `packaging/windows/install-kiosk.ps1` and `packaging/windows/napos-kiosk-startup.cmd`
- **Shared Linux `systemd` user unit**: `packaging/linux/napos-kiosk.service`

`pyproject.toml` is the single source of truth for package metadata (`name = "not-another-pos"`, `version = "0.0.1"`, `GPL-3.0-or-later`, Python `>= 3.12`, and console entry point `napos = "napos.__main__:main"`). Update package versions here when cutting a release.

## Preparing the Linux package runtime

Prepare the offline wheelhouse on the target distribution and architecture with its system Python. Include it in the source archive for the Arch, Ubuntu or Fedora build. The package build verifies the lockfile hashes and fails if a compatible wheel is absent.

```bash
mkdir -p packaging/wheelhouse
uv export --locked --no-dev --no-emit-project -o packaging/wheelhouse/requirements.txt
/usr/bin/python3 -m pip download --only-binary=:all: --require-hashes \
  -r packaging/wheelhouse/requirements.txt -d packaging/wheelhouse
```

The Linux templates install the application runtime dependencies and their transitive requirements into the package. Rebuild the package with a compatible wheelhouse after upgrading the system Python minor version. On a clean target, run `/usr/bin/napos --help` before enabling the kiosk service.

## Kiosk Boot Startup

### Linux (`systemd` user service)

The `napos-kiosk.service` unit starts the till in fullscreen mode inside the graphical session of a dedicated unprivileged till user and restarts automatically on failure (`Restart=on-failure`).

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
   Environment=NAPOS_DATA_DIR=%h/path/to/your-till-folder
   ```

### Windows 10/11

Run `packaging/windows/install-kiosk.ps1` as the till user to install the package into a private virtual environment and create a Windows Startup shortcut launching `napos-gui --trial <dir> --fullscreen`, or copy `packaging/windows/napos-kiosk-startup.cmd` into `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\`.

## Security Rules

- Keep the till data directory inside the till user's private home/profile directory (`%h/.local/share/napos/till` on Linux, `%LOCALAPPDATA%\napos\till` on Windows).
- Never hardcode a database password, recovery key, or `till.key` path in any service unit, shortcut, or packaging file.
- Never copy `till.key` into database backups. See `docs/RUNBOOK.md` for recovery steps.
