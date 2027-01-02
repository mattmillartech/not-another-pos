# Third-Party Runtime Compliance & LGPL Qt Relinking Guide

> **License status**: Starting with version `0.0.2`, Not Another POS is licensed under unmodified **`BUSL-1.1`** (source-available, converting automatically to **`GPL-3.0-or-later`** on each version's fixed Change Date; Licensor: Matt Millar, carrying on business as Matt Millar Technology Solutions — see `LICENSE`, `CHANGE_DATES.md`, and `pyproject.toml`). Legacy `0.0.1` commits remain permanently under `GPL-3.0-or-later`. This document and the accompanying packaging tooling (`packaging/ci/check_installed.py`) qualify a minimal, allowlisted `LGPL-3.0-only` Qt runtime and third-party notice/SBOM inventory (see Issues #480 and #479). No third-party component is relicensed.

## 1. Allowlisted LGPL-Compatible Qt Runtime

Not Another POS imports only 5 PySide6 modules (`QtCore`, `QtGui`, `QtQml`, `QtQuick`, `QtWidgets`) and 4 QML module trees (`QtQuick`, `QtQuick.Controls`, `QtQuick.Controls.Basic`, `QtQuick.Layouts`). The application uses its own QML on-screen keyboard (`NameScreen.qml` and `Keypad.qml`) rather than Qt Virtual Keyboard.

During package staging (`packaging/ci/check_installed.py prepare`), the staged `PySide6-Essentials==6.12.1` and `shiboken6==6.12.1` wheels are pruned to an explicit, minimal LGPL-3.0-only allowlist:

- **PySide6 Python bindings (7)**: `QtCore`, `QtGui`, `QtQml`, `QtQuick`, `QtWidgets` (directly imported by NAPOS), plus `QtNetwork` and `QtOpenGL` (transitively imported by `PySide6.QtQml` / `PySide6.QtQuick` via `libshiboken`).
- **QML modules**: `QtQml` (root, `Models`, `WorkerScript`), `QtQuick` (root, `Controls` [root, `impl`, `Basic`, `Basic/impl`, `Fusion`, `FluentWinUI3`, `Windows`], `Layouts`, `Templates`, `Window`).
- **Qt plugins**:
  - **Linux**: `platforms` (`libqxcb.so`, `libqwayland.so`, `libqoffscreen.so`, `libqminimal.so`), `xcbglintegrations` (`libqxcb-egl-integration.so`, `libqxcb-glx-integration.so`), `wayland-graphics-integration-client` (`libqt-plugin-wayland-egl.so`, `libshm-emulation-server.so`), `wayland-shell-integration` (`libxdg-shell.so`), `wayland-decoration-client` (`libbradient.so`, `libadwaita.so`), `platforminputcontexts` (`libcomposeplatforminputcontextplugin.so`, `libibusplatforminputcontextplugin.so`), `imageformats` (`libqgif.so`, `libqico.so`, `libqjpeg.so`, `libqsvg.so`, `libqwebp.so`), `iconengines` (`libqsvgicon.so`).
  - **Windows**: `platforms` (`qwindows.dll`, `qoffscreen.dll`, `qminimal.dll`), `imageformats` (`qgif.dll`, `qico.dll`, `qjpeg.dll`, `qsvg.dll`, `qwebp.dll`), `iconengines` (`qsvgicon.dll`), `styles` (`qmodernwindowsstyle.dll`, `qwindowsvistastyle.dll`).
- **Dynamically linked shared libraries**:
  - **Linux ELF `DT_NEEDED` transitive closure (28 libraries)**: `libQt6Core`, `libQt6DBus`, `libQt6Gui`, `libQt6Network`, `libQt6OpenGL`, `libQt6Qml`, `libQt6QmlMeta`, `libQt6QmlModels`, `libQt6QmlWorkerScript`, `libQt6Quick`, `libQt6QuickControls2`, `libQt6QuickControls2Basic`, `libQt6QuickControls2BasicStyleImpl`, `libQt6QuickControls2Fusion`, `libQt6QuickControls2FusionStyleImpl`, `libQt6QuickControls2Impl`, `libQt6QuickLayouts`, `libQt6QuickTemplates2`, `libQt6Svg`, `libQt6WaylandClient`, `libQt6Widgets`, `libQt6XcbQpa`, `libicudata`, `libicui18n`, `libicuuc`, `libpyside6`, `libpyside6qml`, `libshiboken6`.
  - **Windows PE import closure + runtime support DLLs**: Equivalent `Qt6*.dll`, `pyside6*.dll`, `shiboken6*.dll`, and dynamically loaded rendering/MSVC support DLLs (`opengl32sw.dll`, `d3dcompiler_47.dll`, `msvcp140*.dll`, `vcruntime140*.dll`, `concrt140.dll`).

## 2. Excluded GPL-Only Qt Modules & Build-Tool Separation

The following GPL-only Qt runtime components and GPL-3.0-only (with Qt-GPL-exception-1.0) developer/build tools shipped in upstream `PySide6-Essentials` are **explicitly excluded** during package staging and **rejected** during installed-package verification (`packaging/ci/check_installed.py verify`):

| Category | Excluded Components |
| --- | --- |
| Qt Virtual Keyboard | `platforminputcontexts/*virtualkeyboard*`, `qml/QtQuick/VirtualKeyboard` |
| Qt Wayland Compositor | `libQt6WaylandCompositor*`, `libQt6WaylandEglCompositorHwIntegration*`, `plugins/wayland-graphics-integration-server`, `qml/QtWayland/Compositor` |
| Qt Quick Timeline | `libQt6QuickTimeline*`, `qml/QtQuick/Timeline` |
| Qt Lottie | `libQt6Lottie*`, `plugins/vectorimageformats/*lottie*` |
| Qt QML Compiler | `libQt6QmlCompiler*` / `Qt6QmlCompiler.dll` |
| Qt Developer / Build Tools | `Qt/libexec/{qmlcachegen,qmlimportscanner,qmltyperegistrar,rcc,uic}`, `PySide6/{assistant,designer,linguist,lrelease,lupdate,qmlformat,qmllint,qmlls,svgtoqml}` (and `.exe` equivalents), `plugins/designer`, `plugins/qmltooling`, `doc/`, `include/`, `typesystems/`, `glue/`, `scripts/`, `lib/cmake/` |

Developer/build tools (`qmllint`, `qmlformat`, etc.) are used only in CI/development environments and are never redistributed in user-facing runtime packages.

## 3. Third-Party Components, Bundled License Texts & Corresponding Source

Each built package generates a per-platform `SBOM.json` and `THIRD_PARTY_NOTICES.txt` directly from the actual staged runtime contents, and bundles exact, unmodified canonical license texts under `<prefix>/licenses/`:

- `licenses/GPL-3.0-only.txt` — GNU General Public License v3.0 (required companion text per LGPL-3.0-only Section 4(c), Change License text for `BUSL-1.1` conversion, and legacy `0.0.1` application licence text)
- `licenses/LGPL-3.0-only.txt` — GNU Lesser General Public License v3.0 (Qt 6.12.1, PySide6-Essentials 6.12.1, shiboken6 6.12.1)
- `licenses/Apache-2.0.txt` — Apache License 2.0 (OpenSSL statically linked by `sqlcipher3`, Argon2)
- `licenses/BSD-3-Clause-pyserial.txt` — BSD 3-Clause License and copyright for `pyserial 3.5`
- `licenses/BSD-3-Clause-SQLCipher.txt` — BSD 3-Clause License and copyright for SQLCipher Community Edition

`THIRD_PARTY_NOTICES.txt` also embeds verbatim the full unmodified `LGPL-3.0-only.txt` and `GPL-3.0-only.txt` texts, all installed Python wheel `.dist-info/licenses/*` texts, all catalogued bundled font SIL OFL 1.1 texts (`napos/ui/fonts/LICENSE.txt` for Inter and `napos/ui/fonts/OFL-JetBrainsMono.txt` for JetBrains Mono), bundled CPython `LICENSE.txt` (when present), user relinking rights, and the distributor-controlled corresponding-source written offer. `check_installed.py verify` enforces immutable SHA-256 and byte-length verification of every canonical license file and `THIRD_PARTY_NOTICES.txt`, plus bidirectional verification of `napos/ui/fonts/`.

The packaged runtime dependencies are:

| Component | Version | License | Upstream Reference |
| --- | --- | --- | --- |
| `PySide6-Essentials` (pruned runtime subset) | `6.12.1` | `LGPL-3.0-only` | `https://code.qt.io/cgit/pyside/pyside-setup.git/` (tag `v6.12.1`) & `pyside-setup-everywhere-src-6.12.1.tar.xz` / `qt-everywhere-src-6.12.1.tar.xz` |
| `shiboken6` (runtime subset) | `6.12.1` | `LGPL-3.0-only` | `https://code.qt.io/cgit/pyside/pyside-setup.git/` (tag `v6.12.1`) |
| `argon2-cffi` | `25.1.0` | `MIT` | `https://github.com/hynek/argon2-cffi` |
| `argon2-cffi-bindings` | `26.2.0` | `MIT` (Argon2: `CC0-1.0 OR Apache-2.0`) | `https://github.com/hynek/argon2-cffi-bindings` |
| `cffi` | `2.1.1` | `MIT-0` | `https://github.com/python-cffi/cffi` |
| `pycparser` | `3.12` | `BSD-3-Clause` | `https://github.com/eliben/pycparser` |
| `pyserial` | `3.5` | `BSD-3-Clause` | `https://github.com/pyserial/pyserial` |
| `sqlcipher3` (+ bundled SQLCipher, OpenSSL, SQLite) | `0.7.0` | `zlib` (bindings); `BSD-3-Clause` (SQLCipher); `Apache-2.0` (OpenSSL); Public Domain (SQLite) | `https://github.com/coleifer/sqlcipher3`, `https://github.com/sqlcipher/sqlcipher`, `https://github.com/openssl/openssl` |
| Bundled CPython (Debian & Windows) | `3.15.x` | `PSF-2.0` | `https://github.com/python/cpython` |
| Inter Font (`Inter-Regular.otf`, `Inter-Bold.otf`) | bundled | `OFL-1.1` | `https://github.com/rsms/inter` |
| JetBrains Mono Font (`JetBrainsMono-Regular.ttf`) | bundled | `OFL-1.1` | `https://github.com/JetBrains/JetBrainsMono` |

### Distributor-Controlled Corresponding Source Availability (LGPL-3.0-only §4(d) / GPL-3.0-only §6)

Upstream `qt.io` URLs are listed for reference only and **do not by themselves satisfy** distributor-controlled corresponding-source obligations under LGPL-3.0-only / GPL-3.0-only.

- **Distributor-controlled source-only release**:
  - Tag: `third-party-source-qt-6.12.1`
  - Release URL: `https://github.com/mattmillartech/not-another-pos/releases/tag/third-party-source-qt-6.12.1`
  - Published: `2027-01-02T00:36:57Z` (source-only release; not a NAPOS application release or installer)
- **Exact hosted corresponding source archives & checksum manifest for Qt / PySide6 / Shiboken6 `6.12.1`**:
  - `qt-everywhere-src-6.12.1.tar.xz` (`444372928` bytes, SHA-256 `cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f`)
    - Distributor download URL: `https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/qt-everywhere-src-6.12.1.tar.xz`
    - Upstream reference (informational only): `https://download.qt.io/official_releases/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz`
  - `pyside-setup-everywhere-src-6.12.1.tar.xz` (`18260624` bytes, SHA-256 `0aa1cc6fccad1a3d326c01a793597d2c7cc9c81a9da2c2dd37e5d0bab04f2300`)
    - Distributor download URL: `https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/pyside-setup-everywhere-src-6.12.1.tar.xz`
    - Upstream reference (informational only): `https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz` (git tag `v6.12.1`)
  - `vendor-SHA256SUMS` (`206` bytes, SHA-256 `bae908c10010a87bb8aa1611ed3dcc2e07569b321d6e8adcfcbedff133038692`)
    - Distributor download URL: `https://github.com/mattmillartech/not-another-pos/releases/download/third-party-source-qt-6.12.1/vendor-SHA256SUMS`
- **Retention Guard (keep source-only release when retiring old installers)**:
  - The source-only release `third-party-source-qt-6.12.1` (and any release matching tag prefix `third-party-source-`) **must be retained when retiring old NAPOS application installers or binary releases** and kept publicly accessible for at least 3 years after the last distribution of any binary depending on Qt `6.12.1`.
  - This retention guard is embedded in `SBOM.json` (`corresponding_source.retention_guard`), rendered in `THIRD_PARTY_NOTICES.txt`, enforced by `check_installed.py verify`, and guarded programmatically by `is_protected_corresponding_source_release()` / `assert_release_retirement_safe()` in `packaging/ci/check_installed.py` and the dry-run-only retirement planning CLI `packaging/ci/retire_legacy_binaries.py`.
  - **Scope & historical workflow note**: CI build artifacts use 7-day retention (`retention-days: 7`) and there are no public NAPOS application release tags initially (only the source-only `third-party-source-qt-6.12.1` release). Ephemeral CI/PR test artifacts are distinct from authorized official distributions. Adding `verify-release-gate` to new commits validates new runs and does **not** prevent reruns of historical pre-`0.0.2` workflow runs from executing their old committed YAML. `packaging/ci/retire_legacy_binaries.py` is strictly dry-run-only (refusing `--execute`) until a separate audited post-cutover `main`-push qualification and safe deletion proof is completed.
- **Written Offer (valid for at least 3 years)**: Every package also ships a written offer in `THIRD_PARTY_NOTICES.txt` (and structured metadata in `SBOM.json` under `corresponding_source`) to provide any recipient with the complete Corresponding Source for Qt 6.12.1, PySide6-Essentials 6.12.1, and shiboken6 6.12.1 via `https://github.com/mattmillartech/not-another-pos/issues` at no charge beyond reasonable physical distribution cost (or free electronic transfer). Adoption of `BUSL-1.1` is a project decision documented in Issue #479; this document does not assert a legal opinion.

Exact versions and SHA-256 digests of every retained Qt/PySide6/Shiboken6 shared library, Qt plugin, Python binding extension (`binding_files`), retained QML module file (`qml_files`), catalogued bundled font (`bundled_fonts`, covering `.otf` and `.ttf` files for Inter and JetBrains Mono) and bundled font license file (`bundled_font_licenses`), bundled canonical license file (`license_files`), and `THIRD_PARTY_NOTICES.txt` (`notices_file`), plus runtime-queried `sqlcipher3` (`PRAGMA cipher_version`, `PRAGMA cipher_provider_version`) values, are recorded in the installed `SBOM.json` and bidirectionally validated (including fail-closed `napos/ui/fonts/` directory verification for uncatalogued/unrecorded fonts, unexpected files, orphaned font licenses, and verbatim notice embedding) during `check_installed.py verify`.

## 4. Clean-Environment Runtime Trace Qualification

Each packaged artifact is qualified in a clean environment with **zero system-provided Qt fallback** (`QT_PLUGIN_PATH`, `QML_IMPORT_PATH`, `QML2_IMPORT_PATH`, `QT_QPA_PLATFORM_PLUGIN_PATH`, `QT_QPA_PLATFORMTHEME`, `QT_STYLE_OVERRIDE`, `QT_IM_MODULE`, `LD_LIBRARY_PATH`, and `LD_PRELOAD` are cleared; Linux install containers assert zero system Qt packages before and after installing display test helpers; runtime checks assert `QLibraryInfo` paths and `/proc/self/maps` / `EnumProcessModules` contain zero Qt libraries outside the installed prefix).

Verification runs with `QML_IMPORT_TRACE=1` and `QT_DEBUG_PLUGINS=1` under both **normal QML startup** (default disk cache) and **cold / cache-disabled QML** (`QML_DISABLE_DISK_CACHE=1` with a fresh empty cache directory), exercising full `Main.qml` + `CustomerScreen.qml` startup and core end-to-end workflows (catalog, cart, cash tender, simulated receipt printer, simulated serial scale, and application-owned on-screen keyboard `NameScreen.qml` / `Keypad.qml`):

| Package Target | Exercised Display Backends | Verified Platform Plugins | QML Cache Modes |
| --- | --- | --- | --- |
| Debian / Ubuntu (`.deb`) | `offscreen`, real X11 (`xcb` via `xvfb-run`), real Wayland (`wayland` via non-Qt headless `weston`) | `libqoffscreen.so`, `libqxcb.so`, `libqwayland.so` | `normal` + `cold` (`QML_DISABLE_DISK_CACHE=1`) |
| Arch Linux (`.pkg.tar.*`) | `offscreen`, real X11 (`xcb` via `xvfb-run`), real Wayland (`wayland` via non-Qt headless `weston`) | `libqoffscreen.so`, `libqxcb.so`, `libqwayland.so` | `normal` + `cold` (`QML_DISABLE_DISK_CACHE=1`) |
| Fedora (`.rpm`) | `offscreen`, real X11 (`xcb` via `xvfb-run`), real Wayland (`wayland` via non-Qt headless `weston`) | `libqoffscreen.so`, `libqxcb.so`, `libqwayland.so` | `normal` + `cold` (`QML_DISABLE_DISK_CACHE=1`) |
| Windows installer (`.exe`) | `offscreen`, real Windows GUI (`windows`) + kiosk supervisor launch | `qoffscreen.dll`, `qwindows.dll` | `normal` + `cold` (`QML_DISABLE_DISK_CACHE=1`) |

`packaging/ci/check_installed.py trace-verify` parses the captured traces and fails if any loaded Qt plugin, QML plugin, or resolved `qmldir` path falls outside the installed prefix, violates the LGPL-3.0-only allowlist, or loads any denied GPL-only module.

## 5. Per-Platform SBOM, Notice & License Bundle Locations

| Package | Installed Application `LICENSE` (`BUSL-1.1`) | Installed `SBOM.json` | Installed `THIRD_PARTY_NOTICES.txt` | Installed Unmodified `licenses/` |
| --- | --- | --- | --- | --- |
| Debian / Ubuntu (`.deb`) | `/opt/napos/LICENSE` (and `/usr/share/doc/not-another-pos/copyright`) | `/opt/napos/SBOM.json` | `/opt/napos/THIRD_PARTY_NOTICES.txt` | `/opt/napos/licenses/{GPL-3.0-only,LGPL-3.0-only,Apache-2.0,BSD-3-Clause-pyserial,BSD-3-Clause-SQLCipher}.txt` |
| Arch Linux (`.pkg.tar.*`) | `/usr/lib/napos-runtime/LICENSE` (and `/usr/share/licenses/not-another-pos/LICENSE`) | `/usr/lib/napos-runtime/SBOM.json` (and `/usr/share/licenses/not-another-pos/SBOM.json`) | `/usr/lib/napos-runtime/THIRD_PARTY_NOTICES.txt` (and `/usr/share/licenses/not-another-pos/THIRD_PARTY_NOTICES.txt`) | `/usr/lib/napos-runtime/licenses/*.txt` (and `/usr/share/licenses/not-another-pos/licenses/*.txt`) |
| Fedora (`.rpm`) | `/usr/lib/napos-runtime/LICENSE` (and `/usr/share/licenses/not-another-pos/LICENSE`) | `/usr/lib/napos-runtime/SBOM.json` | `/usr/lib/napos-runtime/THIRD_PARTY_NOTICES.txt` | `/usr/lib/napos-runtime/licenses/*.txt` (and `%license` under `/usr/share/licenses/not-another-pos/`) |
| Windows installer (`.exe`) | `%LOCALAPPDATA%\Programs\Not Another POS\LICENSE` | `%LOCALAPPDATA%\Programs\Not Another POS\SBOM.json` | `%LOCALAPPDATA%\Programs\Not Another POS\THIRD_PARTY_NOTICES.txt` | `%LOCALAPPDATA%\Programs\Not Another POS\licenses\*.txt` |

## 6. LGPL-3.0-only Dynamic Library Replacement / Relinking Instructions

Qt 6, PySide6, and Shiboken6 are shipped as distinct dynamically linked shared libraries (`.so` on Linux, `.dll` on Windows). Users may replace any LGPL-3.0-only shared library with an ABI-compatible modified build without rebuilding Not Another POS.

### Debian / Ubuntu (`.deb`, `/opt/napos`)
1. Obtain the corresponding Qt 6.12.1 / PySide6 6.12.1 source from the upstream URLs in Section 3 and build ABI-compatible x86_64 shared libraries.
2. Either replace the target `.so` file under `/opt/napos/python/lib/python3.15/site-packages/PySide6/Qt/lib/`, `.../PySide6/`, or `.../shiboken6/` (with `sudo`), **or** launch Not Another POS with `LD_LIBRARY_PATH` pointing to your replacement library directory:
   ```sh
   LD_LIBRARY_PATH=/path/to/custom-qt-libs /usr/bin/napos --trial "$HOME/.local/share/napos/till"
   ```

### Arch Linux (`.pkg.tar.*`, `/usr/lib/napos-runtime`)
1. Build ABI-compatible x86_64 Qt 6.12.1 / PySide6 6.12.1 shared libraries from the upstream source in Section 3.
2. Either replace the target `.so` file under `/usr/lib/napos-runtime/PySide6/Qt/lib/`, `/usr/lib/napos-runtime/PySide6/`, or `/usr/lib/napos-runtime/shiboken6/` (with `sudo`), **or** run with `LD_LIBRARY_PATH`:
   ```sh
   LD_LIBRARY_PATH=/path/to/custom-qt-libs /usr/bin/napos --trial "$HOME/.local/share/napos/till"
   ```

### Fedora (`.rpm`, `/usr/lib/napos-runtime`)
1. Build ABI-compatible x86_64 Qt 6.12.1 / PySide6 6.12.1 shared libraries from the upstream source in Section 3.
2. Either replace the target `.so` file under `/usr/lib/napos-runtime/PySide6/Qt/lib/`, `/usr/lib/napos-runtime/PySide6/`, or `/usr/lib/napos-runtime/shiboken6/` (with `sudo`), **or** run with `LD_LIBRARY_PATH`:
   ```sh
   LD_LIBRARY_PATH=/path/to/custom-qt-libs /usr/bin/napos --trial "$HOME/.local/share/napos/till"
   ```

### Windows 10 / 11 (`%LOCALAPPDATA%\Programs\Not Another POS`)
1. Close Not Another POS (and its kiosk supervisor if running).
2. Build ABI-compatible x64 Qt 6.12.1 / PySide6 6.12.1 DLLs from the upstream source in Section 3.
3. Replace the target `.dll` file in:
   - `%LOCALAPPDATA%\Programs\Not Another POS\napos-runtime\Lib\site-packages\PySide6\`
   - `%LOCALAPPDATA%\Programs\Not Another POS\napos-runtime\Lib\site-packages\shiboken6\`
4. Restart Not Another POS via the Start menu shortcut or `napos.cmd`.
