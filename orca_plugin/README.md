# OrcaSlicer 2.5+ Plugin: Onshape Bridge

Adds a native **Onshape** tab inside OrcaSlicer (`orca.pages`) so you can pull any Onshape Part Studio—complete with **Composite Part assemblies**, **Face Print Pauses**, **Multi-Plate layouts**, **Multi-Material / AMS extruders**, `Orca Part Config` roles (`support_enforcer`, `support_blocker`, `modifier_part`, `negative_part`), and promoted object-level overrides—straight into OrcaSlicer without running the local FastAPI daemon or headless slicer.

## Features

- **Smart Microversion Caching & Update Checking:** Resolves the Onshape microversion first (1 GET). On **Reload Latest**, unchanged studios reuse the config+bed-hashed cached `.3mf` immediately (`Up to date`, zero STL downloads). Click **Check Updates** to scan all pinned studios for new Onshape commits (`Up to date` vs `Update available` badges), or use **Force Pull** to bypass the cache.
- **Configuration, Branch, Version & Bed Isolation:** Cache directories are keyed by `(did, eid, mid, sha256(configuration + bed_size + STL tolerances))`, and pinned studios include `w`/`v`/`m` + `wvmid` so branches, release versions, configurations, and bed presets (`180×180 MINI`, `250×250`, `256×256`) never overwrite one another.
- **Multi-Assembly, Multi-Plate & Print Pause Inspector:** Groups compiled parts by assembly with per-object overrides and extruder badges, shows multi-plate breakdowns, lists face-anchored print pauses (`Metadata/custom_gcode_per_layer.xml`), and reports parts skipped via `exclude=1` plus total API calls used.
- **Zero External Dependencies:** Bundled into a single pure-stdlib Python file (`urllib`, `zipfile`, `struct`, `xml.etree.ElementTree`) with AST validation verifying zero third-party top-level imports.

## Install (Zero Dependencies)

Build and install the self-contained single-file plugin into OrcaSlicer's `orca_plugins/` directory:

```bash
python3 orca_plugin/build_plugin.py --install
```

To verify that the built bundle in `orca_plugin/dist/onshape_bridge/onshape_bridge.py` is up to date with source files (useful in CI):

```bash
python3 orca_plugin/build_plugin.py --check
```

Or build only and copy `orca_plugin/dist/onshape_bridge/onshape_bridge.py` manually into your OrcaSlicer `orca_plugins/onshape_bridge/` folder:
- **Windows:** `%APPDATA%\OrcaSlicer\orca_plugins\onshape_bridge\`
- **macOS:** `~/Library/Application Support/OrcaSlicer/orca_plugins/onshape_bridge/`
- **Linux:** `${XDG_CONFIG_HOME:-~/.config}/OrcaSlicer/orca_plugins/onshape_bridge/` (also supports Flatpak and Snap directories)

Then restart **OrcaSlicer 2.5+**:
1. Open **File → Plugins**, select **Onshape Bridge**, and confirm it is enabled.
2. Approve the one-time permission prompt (`cad.onshape.com` / configured enterprise HTTPS origin + Onshape/S3 redirect hosts, threads, and local launcher).
3. In the **File → Plugins → Onshape Bridge → Config** tab, enter your Onshape Access Key and Secret Key (from `https://dev-portal.onshape.com/keys`), choose your build plate preset, and click **Save Configuration**.
4. Switch to the **Onshape** tab, optionally click **Test Connection**, paste any Onshape Part Studio URL, and press **Enter** (or click **Pull & Open in Orca** / **Compile Only**) — saved studios stay pinned with one-click **Reload Latest**, **Force Pull**, **Open .3mf**, **Reveal File**, and **Check Updates**.

## Testing

```bash
python3 -m unittest orca_plugin/test_plugin.py -v
```

## Notes on OrcaSlicer 2.5's Plugin API
- Because `orca.host` is currently read-only in OrcaSlicer 2.5 (no mutating `import_3mf` call yet), **Pull & Open in Orca** checks for any native `plater` import hook first and otherwise launches OrcaSlicer directly (detecting `orca-slicer.exe` on Windows, `OrcaSlicer.app` on macOS, and `$APPIMAGE` / `/proc/self/exe` on Linux) so `.3mf` files never open in Windows 3D Builder.
- Enable **Preferences → Allow only one OrcaSlicer instance** so opened `.3mf` files load directly into your existing OrcaSlicer window.
