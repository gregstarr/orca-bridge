# OrcaBridge MVP (Layers 1 & 2)

Zero-friction bridge from an Onshape `Print_Prep` Part Studio to headless Orca Slicer CLI and a local 3D G-code viewer.

## Files Included

- `../featurescript/OrcaPartConfig.fs` — Milestone 2 Onshape FeatureScript (8-key `orca_config` attribute schema).
- `probe_orca.py` — Milestone 1 ground-truth `.3mf` inspector & Orca CLI flag verifier.
- `onshape_client.py` — Milestone 3 microversion-locked Onshape REST client (`m/{mid}` + inline `transientId` readback).
- `threemf_compiler.py` — Milestone 3 pure-Python binary STL reader + multi-part Orca `.3mf` OPC compiler (no `trimesh`/`numpy` install required).
- `orca_runner.py` — Milestone 4 headless `orca-slicer` CLI wrapper, `plate_1.gcode` / `slice_info.config` extractor, G-code DRC check, and GUI launcher.
- `send_to_orca.py` — Compile an Onshape Part Studio straight to an Orca `.3mf` and open it in OrcaSlicer without headless slicing (usable standalone via CLI or via `/send` & `/api/send-to-orca`).
- `app.py` + `static/viewer.html` — Milestones 4 & 5 local FastAPI daemon (`127.0.0.1:8765`) with CORS + Chrome Private Network Access headers and local 3D previewer.
- `bookmarklet.js` — One-click browser bookmarklets for `cad.onshape.com` (**Send to Orca (No Slice)** and **Slice in OrcaBridge**).
- `test_bridge.py` — Automated offline verification test suite (`python3 -m unittest` or `pytest`).

## Quick Start (Managed with `uv`)

1. **Sync dependencies and run the offline test suite:**
   ```bash
   cd orca_bridge
   uv sync
   uv run pytest -v
   # (Or with zero installs: python3 -m unittest test_bridge.py -v)
   ```

2. **Verify Milestone 1 (Ground-Truth `.3mf` & CLI Probe):**
   - Open `samples/compiled_reference.3mf` in Orca Slicer GUI and verify all 3 bodies (`normal_part`, `modifier_part`, `support_blocker`) load locked together with overrides intact.
   - Inspect any Orca-exported `.3mf` or check your local CLI flags:
     ```bash
     uv run probe_orca.py inspect samples/compiled_reference.3mf --dump-xml
     uv run probe_orca.py cli-check --orca "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"
     ```

3. **Install Milestone 2 (Onshape FeatureScript):**
   In Onshape, create a Feature Studio named `OrcaPartConfig`, paste `../featurescript/OrcaPartConfig.fs`, commit a named version, and add **Orca Part Config** to your toolbar.

4. **Configure credentials & Orca profile paths:**
   ```bash
   cp .env.example .env
   # Add ONSHAPE_ACCESS_KEY and ONSHAPE_SECRET_KEY to .env
   # Update Orca binary & profile JSON paths in config.yaml
   ```

5. **Send straight to OrcaSlicer (No Slicing):**
   - **One-click bookmarklet (with daemon running via `uv run app.py`):** Install the **Send to Orca** bookmarklet from `bookmarklet.js` and click it from your Onshape Part Studio tab (opens `/send` → compiles `.3mf` → launches OrcaSlicer directly without slicing).
   - **Standalone CLI (no daemon needed):**
     ```bash
     uv run send_to_orca.py "https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>"
     # Add --no-open --out ~/Downloads/part.3mf to save without launching Orca
     ```

6. **Or run headless slice + 3D G-code viewer:**
   ```bash
   uv run app.py
   ```
   Confirm `http://127.0.0.1:8765/api/health`, install the **Slice in OrcaBridge** bookmarklet from `bookmarklet.js`, and click it from your Onshape `Print_Prep` Part Studio tab.
