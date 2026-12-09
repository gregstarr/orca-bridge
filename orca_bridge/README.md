# OrcaBridge MVP (Layers 1 & 2)

Zero-friction bridge from an Onshape `Print_Prep` Part Studio to headless Orca Slicer CLI and a local 3D G-code viewer.

## Files Included

- `../featurescript/OrcaPartConfig.fs` — Milestone 2 Onshape FeatureScript (8-key `orca_config` attribute schema).
- `probe_orca.py` — Milestone 1 ground-truth `.3mf` inspector & Orca CLI flag verifier.
- `onshape_client.py` — Milestone 3 microversion-locked Onshape REST client (`m/{mid}` + inline `transientId` readback).
- `threemf_compiler.py` — Milestone 3 pure-Python binary STL reader + multi-part Orca `.3mf` OPC compiler (no `trimesh`/`numpy` install required).
- `orca_runner.py` — Milestone 4 headless `orca-slicer` CLI wrapper, `plate_1.gcode` / `slice_info.config` extractor, G-code DRC check, and GUI launcher.
- `app.py` + `static/viewer.html` — Milestones 4 & 5 local FastAPI daemon (`127.0.0.1:8765`) with CORS + Chrome Private Network Access headers and local 3D previewer.
- `bookmarklet.js` — Milestone 5 one-click browser bookmarklet for `cad.onshape.com`.
- `test_bridge.py` — Automated offline verification test suite (`python3 -m unittest` or `pytest`).

## Quick Start

1. **Run the zero-dependency offline verification suite right away:**
   ```bash
   cd orca_bridge
   python3 -m unittest test_bridge.py -v
   ```

2. **Verify Milestone 1 (Ground-Truth `.3mf` & CLI Probe):**
   - Open `samples/compiled_reference.3mf` in Orca Slicer GUI and verify all 3 bodies (`normal_part`, `modifier_part`, `support_blocker`) load locked together with overrides intact.
   - Or inspect a `.3mf` saved from your Orca Slicer version:
     ```bash
     python3 probe_orca.py inspect path/to/your_orca_export.3mf --dump-xml
     python3 probe_orca.py cli-check --orca "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"
     ```

3. **Install Milestone 2 (Onshape FeatureScript):**
   In Onshape, create a Feature Studio named `OrcaPartConfig`, paste `../featurescript/OrcaPartConfig.fs`, commit a named version, and add **Orca Part Config** to your toolbar.

4. **Install Python daemon dependencies & configure credentials:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   cp .env.example .env
   # Add ONSHAPE_ACCESS_KEY and ONSHAPE_SECRET_KEY to .env
   # Update Orca binary & profile JSON paths in config.yaml
   ```

5. **Run the local daemon & test end-to-end:**
   ```bash
   python app.py
   ```
   Confirm `http://127.0.0.1:8765/api/health`, install the bookmarklet from `bookmarklet.js`, and click it from your Onshape `Print_Prep` Part Studio tab.
