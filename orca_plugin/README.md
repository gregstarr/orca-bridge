# OrcaSlicer 2.5+ Plugin: Onshape Bridge

Adds a native **Onshape** tab inside OrcaSlicer (`orca.pages`) so you can pull any Onshape Part Studio—complete with `Orca Part Config` roles (`support_enforcer`, `support_blocker`, `modifier_part`, `negative_part`) and promoted object-level overrides (`enable_support`, `support_type=tree(manual)`, `counterbore_hole_bridging`, etc.)—without running the FastAPI daemon or headless slicer.

## Install (Zero Dependencies)

Build and install the self-contained single-file plugin into OrcaSlicer's `orca_plugins/` directory:

```bash
python3 orca_plugin/build_plugin.py --install
```

Or build only and copy `orca_plugin/dist/onshape_bridge/onshape_bridge.py` manually into your OrcaSlicer `orca_plugins/onshape_bridge/` folder:
- **macOS:** `~/Library/Application Support/OrcaSlicer/orca_plugins/onshape_bridge/`
- **Windows:** `%APPDATA%\OrcaSlicer\orca_plugins\onshape_bridge\`
- **Linux:** `~/.config/OrcaSlicer/orca_plugins/onshape_bridge/`

Then restart **OrcaSlicer 2.5+**:
1. Open **File → Plugins** and confirm **Onshape Bridge** is enabled.
2. Approve the one-time permission prompt (`cad.onshape.com` HTTP access, threads, and local launcher).
3. Switch to the **Onshape** tab, click **API Settings**, and enter your Onshape Access Key and Secret Key (from `https://dev-portal.onshape.com/keys`).
4. Paste any Onshape Part Studio URL and click **Pull & Open in Orca** — saved studios stay pinned for one-click **Reload Latest** with microversion caching.

## Notes on OrcaSlicer 2.5's Plugin API
- Because `orca.host` is currently read-only in OrcaSlicer 2.5 (no mutating `import_3mf` call yet), **Pull & Open in Orca** automatically checks for any native `plater` import method first and otherwise hands the compiled `.3mf` to OrcaSlicer via your OS launcher (plus gives you **Reveal File** if you prefer drag-and-drop).
- All code is 100% Python standard library (`urllib.request`, `zipfile`, `struct`) so nothing needs to be installed into OrcaSlicer's embedded Python.
