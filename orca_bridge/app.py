"""OrcaBridge Local FastAPI Daemon (Layer 2 MVP).

Receives Onshape Part Studio triggers from the browser bookmarklet, locks the
active microversion, reads per-body 'orca_config' FeatureScript attributes, exports
millimeter binary STLs, compiles a multi-part Orca .3mf, runs Orca Slicer CLI
headlessly, and serves the local 3D G-code viewer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel
import yaml

from onshape_client import OnshapeClient
from orca_runner import expand_path, open_in_orca_gui, run_headless_slice
from threemf_compiler import compile_orca_3mf, load_stl_part

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
CONFIG_PATH = BASE_DIR / "config.yaml"
STATIC_DIR = BASE_DIR / "static"

load_dotenv(ENV_PATH, override=True)


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _allowed_origins() -> set[str]:
    cfg = load_config()
    port = int(cfg["server"].get("port", 8765))
    return {
        "https://cad.onshape.com",
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
    }


app = FastAPI(title="OrcaBridge Local Daemon", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_allowed_origins()),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def private_network_access_middleware(request: Request, call_next: Any) -> Response:
    """Satisfy Chrome Private Network Access preflight from HTTPS cad.onshape.com -> 127.0.0.1."""
    if request.method == "OPTIONS":
        response = Response(status_code=204)
    else:
        response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    origin = request.headers.get("origin")
    if origin in _allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


JOBS: dict[str, dict[str, Any]] = {}


def _job_index_path(cache_root: Path) -> Path:
    return cache_root / "_jobs_index.json"


def _persist_job(cache_root: Path, job: dict[str, Any]) -> None:
    JOBS[job["job_id"]] = job
    idx_path = _job_index_path(cache_root)
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    index: dict[str, str] = {}
    if idx_path.exists():
        try:
            index = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            index = {}
    index[job["job_id"]] = str(Path(job["job_dir"]) / "job_manifest.json")
    idx_path.write_text(json.dumps(index, indent=2), encoding="utf-8")


def _get_job_or_404(job_id: str) -> dict[str, Any]:
    if job_id in JOBS:
        return JOBS[job_id]
    cfg = load_config()
    idx_path = _job_index_path(expand_path(cfg["cache"]["root_dir"]))
    if idx_path.exists():
        index = json.loads(idx_path.read_text(encoding="utf-8"))
        manifest_path = index.get(job_id)
        if manifest_path and Path(manifest_path).exists():
            job = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            JOBS[job_id] = job
            return job
    raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")


class SliceRequest(BaseModel):
    did: str
    wvm: str = "w"
    wvmid: str
    eid: str
    configuration: str = ""


@app.get("/api/health")
def health() -> dict[str, Any]:
    cfg = load_config()
    orca_bin = expand_path(cfg["orca"]["binary"])
    return {
        "status": "ok",
        "orca_binary_exists": orca_bin.exists(),
        "orca_binary": str(orca_bin),
        "cache_root": str(expand_path(cfg["cache"]["root_dir"])),
    }


@app.post("/api/slice")
def trigger_slice(req: SliceRequest) -> dict[str, Any]:
    load_dotenv(ENV_PATH, override=True)
    cfg = load_config()
    cache_root = expand_path(cfg["cache"]["root_dir"])
    job_id = uuid.uuid4().hex[:10]

    try:
        client = OnshapeClient(base_url=cfg["onshape"]["base_url"])
        mid = client.lock_microversion(req.did, req.wvm, req.wvmid)
        job_dir = cache_root / req.did / req.eid / mid
        job_dir.mkdir(parents=True, exist_ok=True)

        _, exported_parts = client.export_studio_bundle(
            did=req.did,
            wvm="m",
            wvmid=mid,
            eid=req.eid,
            out_dir=job_dir,
            configuration=req.configuration,
            angle_tolerance=float(cfg["onshape"].get("stl_angle_tolerance", 0.08)),
            chord_tolerance=float(cfg["onshape"].get("stl_chord_tolerance", 0.02)),
        )

        mesh_parts = [
            load_stl_part(p.name, p.stl_path, p.orca_config) for p in exported_parts
        ]
        compiled_3mf = job_dir / "compiled.3mf"
        compile_meta = compile_orca_3mf(
            mesh_parts,
            output_path=compiled_3mf,
            assembly_name="Print_Prep",
            bed_size=(
                float(cfg["build_plate"]["width_mm"]),
                float(cfg["build_plate"]["depth_mm"]),
            ),
        )

        slice_res = run_headless_slice(
            orca_binary=cfg["orca"]["binary"],
            printer_json=cfg["orca"]["printer_json"],
            process_json=cfg["orca"]["process_json"],
            filament_json=cfg["orca"]["filament_json"],
            compiled_3mf=compiled_3mf,
            output_dir=job_dir,
            arrange=int(cfg["orca"].get("arrange", 0)),
            datadir=cfg["orca"].get("datadir"),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    job_record: dict[str, Any] = {
        "job_id": job_id,
        "source": req.model_dump(),
        "microversion_id": mid,
        "job_dir": str(job_dir),
        "compiled_3mf": str(compiled_3mf),
        "sliced_3mf": str(slice_res.sliced_3mf_path),
        "gcode_path": str(slice_res.gcode_path),
        "compile_meta": compile_meta,
        "build_plate": cfg.get("build_plate", {"width_mm": 250, "depth_mm": 250}),
        "stats": slice_res.stats,
        "drc": slice_res.drc,
        "parts": [
            {
                "part_id": p.part_id,
                "name": p.name,
                "orca_config": p.orca_config,
            }
            for p in exported_parts
        ],
    }
    (job_dir / "job_manifest.json").write_text(
        json.dumps(job_record, indent=2), encoding="utf-8"
    )
    _persist_job(cache_root, job_record)
    return {
        "job_id": job_id,
        "microversion_id": mid,
        "stats": slice_res.stats,
        "drc": slice_res.drc,
    }


@app.get("/api/job/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    return _get_job_or_404(job_id)


@app.get("/api/job/{job_id}/gcode")
def get_job_gcode(job_id: str) -> PlainTextResponse:
    job = _get_job_or_404(job_id)
    gcode_path = Path(job["gcode_path"])
    if not gcode_path.exists():
        raise HTTPException(status_code=404, detail="G-code artifact missing")
    return PlainTextResponse(gcode_path.read_text(encoding="utf-8", errors="replace"))


@app.post("/api/open-orca/{job_id}")
def open_orca(job_id: str) -> dict[str, str]:
    job = _get_job_or_404(job_id)
    cfg = load_config()
    open_in_orca_gui(cfg["orca"]["binary"], Path(job["compiled_3mf"]))
    return {"status": "launched", "file": job["compiled_3mf"]}


@app.post("/api/reslice/{job_id}")
def reslice_latest(job_id: str) -> dict[str, Any]:
    job = _get_job_or_404(job_id)
    return trigger_slice(SliceRequest(**job["source"]))


@app.get("/slice", response_class=HTMLResponse)
def slice_launcher_page() -> FileResponse:
    slice_file = STATIC_DIR / "slice.html"
    if not slice_file.exists():
        raise HTTPException(status_code=500, detail="static/slice.html missing")
    return FileResponse(slice_file)


@app.get("/viewer/{job_id}", response_class=HTMLResponse)
def viewer_page(job_id: str) -> FileResponse:
    viewer_file = STATIC_DIR / "viewer.html"
    if not viewer_file.exists():
        raise HTTPException(status_code=500, detail="static/viewer.html missing")
    return FileResponse(viewer_file)


if __name__ == "__main__":
    import uvicorn

    cfg = load_config()
    uvicorn.run(
        "app:app",
        host=cfg["server"]["host"],
        port=int(cfg["server"]["port"]),
        reload=False,
    )
