"""Offline stdlib unit tests for OrcaBridge MVP (unittest & pytest compatible).

Run with:
  python3 -m unittest test_bridge.py -v
  # or: pytest -v
"""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import json
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from onshape_client import decode_fs_map
from orca_runner import analyze_gcode_drc, format_seconds, parse_slice_stats
from probe_orca import inspect_3mf
from threemf_compiler import (
    MeshPartInput,
    build_model_settings_xml,
    compile_orca_3mf,
    load_stl_part,
    read_stl_mesh,
    write_binary_stl,
)


def make_box_mesh(
    x0: float, y0: float, z0: float, x1: float, y1: float, z1: float
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Return a manifold axis-aligned rectangular prism (8 vertices, 12 outward triangles)."""
    verts = [
        (x0, y0, z0),  # 0
        (x1, y0, z0),  # 1
        (x1, y1, z0),  # 2
        (x0, y1, z0),  # 3
        (x0, y0, z1),  # 4
        (x1, y0, z1),  # 5
        (x1, y1, z1),  # 6
        (x0, y1, z1),  # 7
    ]
    faces = [
        # Bottom (-Z)
        (0, 2, 1),
        (0, 3, 2),
        # Top (+Z)
        (4, 5, 6),
        (4, 6, 7),
        # Front (-Y)
        (0, 1, 5),
        (0, 5, 4),
        # Back (+Y)
        (2, 3, 7),
        (2, 7, 6),
        # Left (-X)
        (0, 4, 7),
        (0, 7, 3),
        # Right (+X)
        (1, 2, 6),
        (1, 6, 5),
    ]
    return verts, faces


def make_cylinder_mesh(
    cx: float,
    cy: float,
    z0: float,
    z1: float,
    radius: float,
    segments: int = 24,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Return a closed vertical cylinder mesh."""
    verts: list[tuple[float, float, float]] = [(cx, cy, z0), (cx, cy, z1)]
    faces: list[tuple[int, int, int]] = []

    for i in range(segments):
        theta = (2.0 * math.pi * i) / segments
        x = cx + radius * math.cos(theta)
        y = cy + radius * math.sin(theta)
        verts.append((x, y, z0))
        verts.append((x, y, z1))

    for i in range(segments):
        nxt = (i + 1) % segments
        b0 = 2 + 2 * i
        t0 = b0 + 1
        b1 = 2 + 2 * nxt
        t1 = b1 + 1
        # Bottom cap (-Z)
        faces.append((0, b1, b0))
        # Top cap (+Z)
        faces.append((1, t0, t1))
        # Side quad
        faces.append((b0, b1, t1))
        faces.append((b0, t1, t0))

    return verts, faces


class TestOrcaBridgeMVP(unittest.TestCase):
    def test_binary_stl_roundtrip_and_vertex_deduplication(self) -> None:
        verts, faces = make_box_mesh(-10.0, -5.0, 12.0, 30.0, 25.0, 22.0)
        with tempfile.TemporaryDirectory() as tmp:
            stl_path = Path(tmp) / "bracket.stl"
            write_binary_stl(stl_path, verts, faces)
            # 80-byte header + 4-byte count + 12 * 50-byte triangles
            self.assertEqual(stl_path.stat().st_size, 84 + 12 * 50)

            loaded_verts, loaded_faces = read_stl_mesh(stl_path)
            self.assertEqual(len(loaded_verts), 8)
            self.assertEqual(len(loaded_faces), 12)
            for a, b, c in loaded_faces:
                self.assertTrue(0 <= a < len(loaded_verts))
                self.assertTrue(0 <= b < len(loaded_verts))
                self.assertTrue(0 <= c < len(loaded_verts))

    def test_compile_orca_3mf_grounds_uniformly_and_validates_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Assembly lifted +12.0 mm in Z and offset in X/Y to prove uniform grounding
            bracket_stl = tmp_dir / "01_Main_Sensor_Bracket.stl"
            write_binary_stl(
                bracket_stl, *make_box_mesh(20.0, 10.0, 12.0, 80.0, 50.0, 26.0)
            )

            modifier_stl = tmp_dir / "02_Bore_Reinforcement.stl"
            write_binary_stl(
                modifier_stl, *make_cylinder_mesh(65.0, 30.0, 12.0, 26.0, 8.0, 20)
            )

            blocker_stl = tmp_dir / "03_Bridge_Cavity_Blocker.stl"
            write_binary_stl(
                blocker_stl, *make_box_mesh(32.0, 20.0, 16.0, 48.0, 40.0, 22.0)
            )

            parts = [
                load_stl_part(
                    "Main_Sensor_Bracket",
                    bracket_stl,
                    {
                        "subtype": "normal_part",
                        "wall_loops": "3",
                        "sparse_infill_density": "20%",
                        "sparse_infill_pattern": "gyroid",
                        "enable_support": "1",
                    },
                ),
                load_stl_part(
                    "Bore_Reinforcement",
                    modifier_stl,
                    {
                        "subtype": "modifier_part",
                        "wall_loops": "6",
                        "sparse_infill_density": "100%",
                        "sparse_infill_pattern": "rectilinear",
                    },
                ),
                load_stl_part(
                    "Bridge_Cavity_Blocker",
                    blocker_stl,
                    {
                        "subtype": "support_blocker",
                        "enable_support": "0",
                    },
                ),
            ]

            out_3mf = tmp_dir / "compiled.3mf"
            meta = compile_orca_3mf(
                parts,
                output_path=out_3mf,
                assembly_name="Print_Prep",
                bed_size=(250.0, 250.0),
            )

            self.assertEqual(meta["part_count"], 3)
            # Shift must be exact -12.0 in Z and centered from X=[20..80], Y=[10..50]
            self.assertEqual(meta["ground_shift_mm"], [-50.0, -30.0, -12.0])

            # Verify OPC archive layout and parse every XML / JSON entry
            expected_entries = {
                "[Content_Types].xml",
                "_rels/.rels",
                "3D/3dmodel.model",
                "3D/_rels/3dmodel.model.rels",
                "3D/Objects/object_1.model",
                "Metadata/model_settings.config",
                "Metadata/project_settings.config",
                "Metadata/slice_info.config",
            }
            with zipfile.ZipFile(out_3mf, "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(names, expected_entries)
                for entry in expected_entries:
                    if entry == "Metadata/project_settings.config":
                        json.loads(zf.read(entry).decode("utf-8"))
                    else:
                        ET.fromstring(zf.read(entry))

                # Inspect object_1.model vertices & bounds
                ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
                obj_root = ET.fromstring(zf.read("3D/Objects/object_1.model"))
                objects = obj_root.findall("m:resources/m:object", ns)
                self.assertEqual(len(objects), 3)

                all_z: list[float] = []
                for obj in objects:
                    verts = obj.findall("m:mesh/m:vertices/m:vertex", ns)
                    tris = obj.findall("m:mesh/m:triangles/m:triangle", ns)
                    self.assertGreater(len(verts), 0)
                    self.assertGreater(len(tris), 0)
                    for v in verts:
                        all_z.append(float(v.attrib["z"]))
                    for t in tris:
                        for attr in ("v1", "v2", "v3"):
                            idx = int(t.attrib[attr])
                            self.assertTrue(0 <= idx < len(verts))
                self.assertAlmostEqual(min(all_z), 0.0, places=4)

            # Verify Milestone 1 probe_orca inspector parses all 3 parts and overrides
            report = inspect_3mf(out_3mf)
            self.assertEqual(report["entry_count"], 8)
            self.assertEqual(report["root_metadata"].get("OrcaSlicer"), "2.5.3")
            self.assertEqual(report["root_metadata"].get("BambuStudio:3mfVersion"), "1")
            self.assertEqual(len(report["parts"]), 3)
            self.assertEqual(report["parts"][0]["object_id"], "4")
            self.assertEqual(report["parts"][0]["subtype"], "normal_part")
            self.assertEqual(report["parts"][1]["subtype"], "modifier_part")
            self.assertEqual(
                report["parts"][1]["metadata"]["sparse_infill_density"], "100%"
            )
            self.assertEqual(report["parts"][1]["metadata"]["wall_loops"], "6")
            self.assertEqual(report["parts"][2]["subtype"], "support_blocker")
            self.assertEqual(report["parts"][2]["metadata"]["enable_support"], "0")

    def test_decode_fs_map_unwraps_onshape_btfs_payload(self) -> None:
        sample_result = {
            "typeName": "BTFSValueMap",
            "message": {
                "value": [
                    {
                        "typeName": "BTFSValueMapEntry",
                        "message": {
                            "key": {
                                "typeName": "BTFSValueString",
                                "message": {"value": "JHD"},
                            },
                            "value": {
                                "typeName": "BTFSValueMap",
                                "message": {
                                    "value": [
                                        {
                                            "typeName": "BTFSValueMapEntry",
                                            "message": {
                                                "key": {
                                                    "typeName": "BTFSValueString",
                                                    "message": {"value": "subtype"},
                                                },
                                                "value": {
                                                    "typeName": "BTFSValueString",
                                                    "message": {
                                                        "value": "modifier_part"
                                                    },
                                                },
                                            },
                                        },
                                        {
                                            "typeName": "BTFSValueMapEntry",
                                            "message": {
                                                "key": {
                                                    "typeName": "BTFSValueString",
                                                    "message": {
                                                        "value": "sparse_infill_density"
                                                    },
                                                },
                                                "value": {
                                                    "typeName": "BTFSValueString",
                                                    "message": {"value": "100%"},
                                                },
                                            },
                                        },
                                    ]
                                },
                            },
                        },
                    }
                ]
            },
        }
        decoded = decode_fs_map(sample_result)
        self.assertEqual(
            decoded,
            {
                "JHD": {
                    "subtype": "modifier_part",
                    "sparse_infill_density": "100%",
                }
            },
        )

    def test_parse_slice_stats_and_drc_checks(self) -> None:
        slice_info_xml = (
            '<config><plate>'
            '<metadata key="prediction" value="2538"/>'
            '<metadata key="weight" value="20.93"/>'
            '<filament used_m="6.84"/>'
            "</plate></config>"
        )
        gcode_sample = "\n".join(
            [
                "; total layer number = 3",
                ";LAYER_CHANGE",
                ";TYPE:Outer wall",
                "G1 X10 Y10 E0.5 F1800",
                ";LAYER_CHANGE",
                ";TYPE:Overhang wall",
                "G1 X20 Y10 E0.9 F1200",
                ";LAYER_CHANGE",
                ";TYPE:Bridge",
                "G1 X30 Y10 E1.2 F1400",
            ]
        )
        stats = parse_slice_stats(slice_info_xml, gcode_sample)
        self.assertEqual(stats["estimated_seconds"], 2538)
        self.assertEqual(stats["estimated_time_label"], "42m 18s")
        self.assertEqual(stats["filament_weight_g"], 20.93)
        self.assertEqual(stats["filament_length_m"], 6.84)
        self.assertEqual(stats["layer_count"], 3)
        self.assertEqual(format_seconds(3725), "1h 2m")

        drc = analyze_gcode_drc(gcode_sample)
        self.assertEqual(drc["outer_wall_moves"], 1)
        self.assertEqual(drc["overhang_layer_count"], 1)
        self.assertEqual(drc["bridge_layer_count"], 1)
        self.assertEqual(drc["warnings"], [])

        # Vanished outer wall case
        vanished_gcode = ";LAYER_CHANGE\n;TYPE:Sparse infill\nG1 X5 Y5 E0.2\n"
        drc_warn = analyze_gcode_drc(vanished_gcode)
        self.assertEqual(drc_warn["outer_wall_moves"], 0)
        self.assertEqual(len(drc_warn["warnings"]), 1)

        # Fallback G-code footer parsing when slice_info.config is empty
        fallback_gcode = "\n".join(
            [
                ";LAYER_CHANGE",
                ";LAYER_CHANGE",
                "; estimated printing time (normal mode) = 18m 12s",
                "; filament used [g] = 11.45",
                "; filament used [mm] = 3820.0",
            ]
        )
        fb_stats = parse_slice_stats("", fallback_gcode)
        self.assertEqual(fb_stats["estimated_time_label"], "18m 12s")
        self.assertEqual(fb_stats["filament_weight_g"], 11.45)
        self.assertEqual(fb_stats["filament_length_m"], 3.82)
        self.assertEqual(fb_stats["layer_count"], 2)

    def test_build_model_settings_escapes_xml_special_chars(self) -> None:
        xml_str = build_model_settings_xml(
            [
                MeshPartInput(
                    name='Bracket <M3> & "Pin"',
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={"subtype": "normal_part", "wall_loops": "4"},
                )
            ]
        )
        root = ET.fromstring(xml_str)
        part = root.find("object/part")
        self.assertIsNotNone(part)
        assert part is not None
        meta = {m.attrib["key"]: m.attrib["value"] for m in part.findall("metadata")}
        self.assertEqual(meta["name"], 'Bracket <M3> & "Pin"')
        self.assertEqual(meta["wall_loops"], "4")

    def test_onshape_client_validates_and_strips_keys(self) -> None:
        from onshape_client import OnshapeClient

        with self.assertRaises(ValueError):
            OnshapeClient(access_key="YOUR_ONSHAPE_ACCESS_KEY", secret_key="abc")
        with self.assertRaises(ValueError):
            OnshapeClient(access_key="", secret_key="abc")

        client = OnshapeClient(access_key="  ak_1234  ", secret_key="  sk_5678 \n")
        self.assertEqual(client.access_key, "ak_1234")
        self.assertEqual(client.secret_key, "sk_5678")

    def test_decode_fs_map_unwraps_onshape_v6_bttype_payload(self) -> None:
        v6_result = {
            "btType": "BTFSValueMap-59",
            "value": [
                {
                    "btType": "BTFSValueMapEntry-2077",
                    "key": {"btType": "BTFSValueString-1422", "value": "JHD"},
                    "value": {
                        "btType": "BTFSValueMap-59",
                        "value": [
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "subtype"},
                                "value": {"btType": "BTFSValueString-1422", "value": "modifier_part"},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "wall_loops"},
                                "value": {"btType": "BTFSValueString-1422", "value": "6"},
                            },
                        ],
                    },
                }
            ],
        }
        self.assertEqual(
            decode_fs_map(v6_result),
            {"JHD": {"subtype": "modifier_part", "wall_loops": "6"}},
        )

    def test_resolve_orca_datadir_detects_system_root(self) -> None:
        from orca_runner import resolve_orca_datadir

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "OrcaSlicer"
            (root / "system").mkdir(parents=True)
            preset = root / "user" / "default" / "machine" / "Prusa MINI 0.4 nozzle - greg.json"
            preset.parent.mkdir(parents=True)
            preset.write_text("{}", encoding="utf-8")

            found = resolve_orca_datadir([str(preset)])
            self.assertEqual(found, root.resolve())

    def test_decode_fs_map_unwraps_fqn_belmonttech_payload(self) -> None:
        fqn_result = {
            "btType": "com.belmonttech.serialize.fsvalue.BTFSValueMap",
            "value": [
                {
                    "btType": "com.belmonttech.serialize.fsvalue.BTFSValueMapEntry",
                    "key": {
                        "btType": "com.belmonttech.serialize.fsvalue.BTFSValueString",
                        "value": "JHD",
                    },
                    "value": {
                        "btType": "com.belmonttech.serialize.fsvalue.BTFSValueMap",
                        "value": [
                            {
                                "btType": "com.belmonttech.serialize.fsvalue.BTFSValueMapEntry",
                                "key": {
                                    "btType": "com.belmonttech.serialize.fsvalue.BTFSValueString",
                                    "value": "subtype",
                                },
                                "value": {
                                    "btType": "com.belmonttech.serialize.fsvalue.BTFSValueString",
                                    "value": "modifier_part",
                                },
                            },
                            {
                                "btType": "com.belmonttech.serialize.fsvalue.BTFSValueMapEntry",
                                "key": {
                                    "btType": "com.belmonttech.serialize.fsvalue.BTFSValueString",
                                    "value": "sparse_infill_density",
                                },
                                "value": {
                                    "btType": "com.belmonttech.serialize.fsvalue.BTFSValueString",
                                    "value": "100%",
                                },
                            },
                        ],
                    },
                }
            ],
        }
        self.assertEqual(
            decode_fs_map(fqn_result),
            {"JHD": {"subtype": "modifier_part", "sparse_infill_density": "100%"}},
        )

    def test_extra_overrides_parsing_and_arbitrary_key_passthrough(self) -> None:
        from threemf_compiler import parse_extra_overrides

        parsed = parse_extra_overrides(
            "ironing_type = top, fuzzy_skin=outside; top_shell_layers=6\nbridge_flow=0.9,"
        )
        self.assertEqual(
            parsed,
            {
                "ironing_type": "top",
                "fuzzy_skin": "outside",
                "top_shell_layers": "6",
                "bridge_flow": "0.9",
            },
        )
        with self.assertRaises(ValueError):
            parse_extra_overrides("ironing_type top")
        with self.assertRaises(ValueError):
            parse_extra_overrides("bad key=1")

        # Verify arbitrary keys pass through into model_settings.config XML
        xml_str = build_model_settings_xml(
            [
                MeshPartInput(
                    name="Bracket",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={
                        "subtype": "modifier_part",
                        "wall_loops": "4",
                        "extra_overrides": "ironing_type=top, seam_position=aligned, wall_loops=6",
                    },
                )
            ]
        )
        root = ET.fromstring(xml_str)
        part = root.find("object/part")
        assert part is not None
        meta = {m.attrib["key"]: m.attrib["value"] for m in part.findall("metadata")}
        self.assertEqual(meta["wall_loops"], "6")
        self.assertEqual(meta["ironing_type"], "top")
        self.assertEqual(meta["seam_position"], "aligned")
        self.assertNotIn("extra_overrides", meta)

    def test_smart_support_config_filtering_and_number_decoding(self) -> None:
        fs_payload = {
            "btType": "BTFSValueMap-59",
            "value": [
                {
                    "btType": "BTFSValueMapEntry-2077",
                    "key": {"btType": "BTFSValueString-1422", "value": "JSD"},
                    "value": {
                        "btType": "BTFSValueMap-59",
                        "value": [
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "subtype"},
                                "value": {"btType": "BTFSValueString-1422", "value": "normal_part"},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "wall_loops"},
                                "value": {"btType": "BTFSValueNumber-772", "value": 1.0},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "bottom_shell_layers"},
                                "value": {"btType": "BTFSValueNumber-772", "value": 0.0},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "top_shell_layers"},
                                "value": {"btType": "BTFSValueNumber-772", "value": 3.0},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "sparse_infill_pattern"},
                                "value": {"btType": "BTFSValueString-1422", "value": "lightning"},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "sparse_infill_density"},
                                "value": {"btType": "BTFSValueString-1422", "value": "15%"},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "enable_support"},
                                "value": {"btType": "BTFSValueString-1422", "value": "0"},
                            },
                            {
                                "btType": "BTFSValueMapEntry-2077",
                                "key": {"btType": "BTFSValueString-1422", "value": "orca_support_role"},
                                "value": {"btType": "BTFSValueString-1422", "value": "smart_drum"},
                            },
                        ],
                    },
                }
            ],
        }
        decoded = decode_fs_map(fs_payload)
        self.assertEqual(decoded["JSD"]["wall_loops"], "1")
        self.assertEqual(decoded["JSD"]["bottom_shell_layers"], "0")
        self.assertEqual(decoded["JSD"]["top_shell_layers"], "3")

        xml_str = build_model_settings_xml(
            [
                MeshPartInput(
                    name="SUP_Drum_1",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config=decoded["JSD"],
                ),
                MeshPartInput(
                    name="SUP_Blocker_1",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={
                        "subtype": "support_blocker",
                        "orca_support_role": "blocker",
                    },
                ),
            ]
        )
        root = ET.fromstring(xml_str)
        parts = root.findall("object/part")
        self.assertEqual(len(parts), 2)
        drum_meta = {m.attrib["key"]: m.attrib["value"] for m in parts[0].findall("metadata")}
        self.assertEqual(drum_meta["wall_loops"], "1")
        self.assertEqual(drum_meta["bottom_shell_layers"], "0")
        self.assertEqual(drum_meta["top_shell_layers"], "3")
        self.assertEqual(drum_meta["sparse_infill_pattern"], "lightning")
        self.assertEqual(drum_meta["sparse_infill_density"], "15%")
        self.assertEqual(drum_meta["enable_support"], "0")
        self.assertNotIn("orca_support_role", drum_meta)

        blocker_meta = {m.attrib["key"]: m.attrib["value"] for m in parts[1].findall("metadata")}
        self.assertEqual(parts[1].attrib["subtype"], "support_blocker")
        self.assertEqual(blocker_meta["extruder"], "0")
        self.assertNotIn("orca_support_role", blocker_meta)

        # Smart-support-only assembly still falls back to enable_support="0" on <object>
        obj = root.find("object")
        assert obj is not None
        obj_meta = {m.attrib["key"]: m.attrib["value"] for m in obj.findall("metadata")}
        self.assertEqual(obj_meta["enable_support"], "0")

    def test_object_level_overrides_promoted_without_blocker_or_drum_clobber(self) -> None:
        xml_str = build_model_settings_xml(
            [
                MeshPartInput(
                    name="Main_Housing",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={
                        "subtype": "normal_part",
                        "enable_support": "1",
                        "support_type": "tree(manual)",
                        "counterbore_hole_bridging": "partiallybridge",
                        "extra_overrides": "support_style=tree_organic, support_on_build_plate_only=1, wall_loops=4",
                    },
                ),
                MeshPartInput(
                    name="Overhang_Enforcer",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={"subtype": "support_enforcer"},
                ),
                MeshPartInput(
                    name="Cavity_Blocker",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={
                        "subtype": "support_blocker",
                        "enable_support": "0",
                    },
                ),
                MeshPartInput(
                    name="SUP_Drum_1",
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={
                        "subtype": "normal_part",
                        "enable_support": "0",
                        "orca_support_role": "smart_drum",
                    },
                ),
            ]
        )
        root = ET.fromstring(xml_str)
        obj = root.find("object")
        assert obj is not None
        obj_meta = {m.attrib["key"]: m.attrib["value"] for m in obj.findall("metadata")}

        # Object-level settings promoted cleanly without being clobbered by blocker or smart drum
        self.assertEqual(obj_meta["enable_support"], "1")
        self.assertEqual(obj_meta["support_type"], "tree(manual)")
        self.assertEqual(obj_meta["support_style"], "tree_organic")
        self.assertEqual(obj_meta["support_on_build_plate_only"], "1")
        self.assertEqual(obj_meta["counterbore_hole_bridging"], "partiallybridge")
        # Region-level settings stay on <part> only, never promoted to <object>
        self.assertNotIn("wall_loops", obj_meta)

        # Support enforcer still preserves its subtype
        parts = obj.findall("part")
        self.assertEqual(parts[1].attrib["subtype"], "support_enforcer")

    def test_support_enforcer_can_promote_support_type_when_main_part_omits_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "enforcer_tree.3mf"
            box_v, box_f = make_box_mesh(0.0, 0.0, 0.0, 20.0, 20.0, 10.0)
            enf_v, enf_f = make_box_mesh(5.0, 5.0, 2.0, 15.0, 15.0, 8.0)
            compile_orca_3mf(
                [
                    MeshPartInput("Body", box_v, box_f, {"subtype": "normal_part"}),
                    MeshPartInput(
                        "Enforcer",
                        enf_v,
                        enf_f,
                        {
                            "subtype": "support_enforcer",
                            "enable_support": "1",
                            "extra_overrides": "support_type=tree(manual), counterbore_hole_bridging=sacrificiallayer",
                        },
                    ),
                ],
                output_path=out_3mf,
            )
            report = inspect_3mf(out_3mf)
            self.assertEqual(len(report["objects"]), 1)
            obj_meta = report["objects"][0]["metadata"]
            self.assertEqual(obj_meta["enable_support"], "1")
            self.assertEqual(obj_meta["support_type"], "tree(manual)")
            self.assertEqual(obj_meta["counterbore_hole_bridging"], "sacrificiallayer")

    def test_send_to_orca_url_parsing_and_compile_without_slicing(self) -> None:
        from types import SimpleNamespace
        from send_to_orca import compile_onshape_studio_to_3mf, parse_onshape_url

        parsed = parse_onshape_url(
            "https://cad.onshape.com/documents/doc123/w/work456/e/elem789?configuration=Size%3DLarge"
        )
        self.assertEqual(
            parsed,
            {
                "did": "doc123",
                "wvm": "w",
                "wvmid": "work456",
                "eid": "elem789",
                "configuration": "Size=Large",
            },
        )
        with self.assertRaises(ValueError):
            parse_onshape_url("https://example.com/not-onshape")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache_root = tmp_dir / "cache"

            class FakeOnshapeClient:
                def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                    return "mv_deadbeef"

                def export_studio_bundle(self, **kwargs):
                    out_dir: Path = kwargs["out_dir"]
                    stl1 = out_dir / "01_Main.stl"
                    stl2 = out_dir / "02_Enf.stl"
                    write_binary_stl(stl1, *make_box_mesh(0.0, 0.0, 0.0, 20.0, 20.0, 10.0))
                    write_binary_stl(stl2, *make_box_mesh(4.0, 4.0, 2.0, 12.0, 12.0, 8.0))
                    return kwargs["wvmid"], [
                        SimpleNamespace(
                            part_id="P1",
                            name="Main",
                            stl_path=stl1,
                            orca_config={
                                "subtype": "normal_part",
                                "enable_support": "1",
                                "support_type": "tree(manual)",
                                "counterbore_hole_bridging": "partiallybridge",
                            },
                        ),
                        SimpleNamespace(
                            part_id="P2",
                            name="Enforcer",
                            stl_path=stl2,
                            orca_config={"subtype": "support_enforcer"},
                        ),
                    ]

            cfg = {
                "cache": {"root_dir": str(cache_root)},
                "onshape": {
                    "base_url": "https://cad.onshape.com",
                    "stl_angle_tolerance": 0.08,
                    "stl_chord_tolerance": 0.02,
                },
                "build_plate": {"width_mm": 180, "depth_mm": 180},
            }

            result = compile_onshape_studio_to_3mf(
                did="doc123",
                wvm="w",
                wvmid="work456",
                eid="elem789",
                cfg=cfg,
                client=FakeOnshapeClient(),  # type: ignore[arg-type]
            )
            compiled_3mf = result["compiled_3mf"]
            self.assertTrue(compiled_3mf.exists())
            self.assertEqual(result["microversion_id"], "mv_deadbeef")
            self.assertEqual(result["compile_meta"]["part_count"], 2)

            report = inspect_3mf(compiled_3mf)
            obj_meta = report["objects"][0]["metadata"]
            self.assertEqual(obj_meta["enable_support"], "1")
            self.assertEqual(obj_meta["support_type"], "tree(manual)")
            self.assertEqual(obj_meta["counterbore_hole_bridging"], "partiallybridge")
            self.assertEqual(report["parts"][1]["subtype"], "support_enforcer")

    def test_multi_part_plate_creates_separate_assemblies_with_independent_supports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "multi_assembly.3mf"

            # Part A: Housing on the left (X=[0..40], Y=[0..40], Z=[10..30]) with Tree(manual)
            housing = MeshPartInput(
                name="Housing",
                vertices=make_box_mesh(0.0, 0.0, 10.0, 40.0, 40.0, 30.0)[0],
                faces=make_box_mesh(0.0, 0.0, 10.0, 40.0, 40.0, 30.0)[1],
                orca_config={
                    "subtype": "normal_part",
                    "enable_support": "1",
                    "support_type": "tree(manual)",
                    "counterbore_hole_bridging": "partiallybridge",
                },
            )
            housing_enforcer = MeshPartInput(
                name="Housing_Enforcer",
                vertices=make_box_mesh(10.0, 10.0, 12.0, 30.0, 30.0, 20.0)[0],
                faces=make_box_mesh(10.0, 10.0, 12.0, 30.0, 30.0, 20.0)[1],
                orca_config={"subtype": "support_enforcer"},
            )
            # Smart drum sitting 0.2mm below an overhang on Housing, plus touching base flange & cap
            housing_drum = MeshPartInput(
                name="SUP_Drum_1",
                vertices=make_box_mesh(12.0, 12.0, 10.4, 28.0, 28.0, 19.4)[0],
                faces=make_box_mesh(12.0, 12.0, 10.4, 28.0, 28.0, 19.4)[1],
                orca_config={
                    "subtype": "normal_part",
                    "enable_support": "0",
                    "orca_support_role": "smart_drum",
                },
            )
            housing_flange = MeshPartInput(
                name="SUP_Flange_1",
                vertices=make_box_mesh(10.0, 10.0, 10.0, 30.0, 30.0, 10.4)[0],
                faces=make_box_mesh(10.0, 10.0, 10.0, 30.0, 30.0, 10.4)[1],
                orca_config={
                    "subtype": "normal_part",
                    "enable_support": "0",
                    "orca_support_role": "base_flange",
                },
            )
            housing_cap = MeshPartInput(
                name="SUP_Cap_1",
                vertices=make_box_mesh(12.0, 12.0, 19.4, 28.0, 28.0, 19.8)[0],
                faces=make_box_mesh(12.0, 12.0, 19.4, 28.0, 28.0, 19.8)[1],
                orca_config={
                    "subtype": "normal_part",
                    "extruder": "2",
                    "enable_support": "0",
                    "orca_support_role": "interface_cap",
                },
            )

            # Part B: Bracket on the right (X=[60..100], Y=[0..40], Z=[10..22]) with Normal(auto)
            bracket = MeshPartInput(
                name="Bracket",
                vertices=make_box_mesh(60.0, 0.0, 10.0, 100.0, 40.0, 22.0)[0],
                faces=make_box_mesh(60.0, 0.0, 10.0, 100.0, 40.0, 22.0)[1],
                orca_config={
                    "subtype": "normal_part",
                    "enable_support": "1",
                    "support_type": "normal(auto)",
                },
            )
            bracket_mod = MeshPartInput(
                name="Bracket_Modifier",
                vertices=make_cylinder_mesh(80.0, 20.0, 10.0, 22.0, 6.0, 16)[0],
                faces=make_cylinder_mesh(80.0, 20.0, 10.0, 22.0, 6.0, 16)[1],
                orca_config={"subtype": "modifier_part", "wall_loops": "6"},
            )
            bracket_blocker = MeshPartInput(
                name="Bracket_Blocker",
                vertices=make_box_mesh(64.0, 8.0, 12.0, 74.0, 32.0, 18.0)[0],
                faces=make_box_mesh(64.0, 8.0, 12.0, 74.0, 32.0, 18.0)[1],
                orca_config={"subtype": "support_blocker", "enable_support": "0"},
            )
            bracket_fin = MeshPartInput(
                name="SUP_Fin_1",
                vertices=make_box_mesh(100.4, 19.5, 10.0, 112.0, 20.5, 20.0)[0],
                faces=make_box_mesh(100.4, 19.5, 10.0, 112.0, 20.5, 20.0)[1],
                orca_config={
                    "subtype": "normal_part",
                    "enable_support": "0",
                    "orca_support_role": "anti_wobble_fin",
                },
            )

            # Intentionally shuffle order to prove order-independent grouping
            parts = [
                housing_flange,
                bracket_mod,
                housing,
                bracket_fin,
                bracket,
                housing_cap,
                housing_enforcer,
                bracket_blocker,
                housing_drum,
            ]
            meta = compile_orca_3mf(
                parts,
                output_path=out_3mf,
                assembly_name="Print_Prep",
                bed_size=(250.0, 250.0),
            )

            self.assertEqual(meta["assembly_count"], 2)
            self.assertEqual(meta["part_count"], 9)

            with zipfile.ZipFile(out_3mf, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("3D/Objects/object_1.model", names)
                self.assertIn("3D/Objects/object_2.model", names)
                for entry in names:
                    if entry == "Metadata/project_settings.config":
                        json.loads(zf.read(entry).decode("utf-8"))
                    else:
                        ET.fromstring(zf.read(entry))

                # Verify relationships reference both object files
                rels = ET.fromstring(zf.read("3D/_rels/3dmodel.model.rels"))
                rel_targets = {el.attrib["Target"] for el in rels}
                self.assertEqual(
                    rel_targets,
                    {"/3D/Objects/object_1.model", "/3D/Objects/object_2.model"},
                )

                # Verify 3dmodel.model has 2 top-level objects & 2 build items spaced by exact relative X
                ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
                root_m = ET.fromstring(zf.read("3D/3dmodel.model"))
                build_items = root_m.findall("m:build/m:item", ns)
                self.assertEqual(len(build_items), 2)
                tx_vals = [float(it.attrib["transform"].split()[9]) for it in build_items]
                # Housing center X=20, Bracket+Fin center X=(60+112)/2=86 -> delta X = 66.0mm
                self.assertAlmostEqual(tx_vals[1] - tx_vals[0], 66.0, places=2)

                # Verify each assembly's model_settings has independent support types & correct children
                report = inspect_3mf(out_3mf)
                self.assertEqual(len(report["objects"]), 2)
                objs_by_name = {o["metadata"]["name"]: o for o in report["objects"]}
                self.assertIn("Housing", objs_by_name)
                self.assertIn("Bracket", objs_by_name)

                self.assertEqual(objs_by_name["Housing"]["metadata"]["support_type"], "tree(manual)")
                self.assertEqual(
                    objs_by_name["Housing"]["metadata"]["counterbore_hole_bridging"],
                    "partiallybridge",
                )
                self.assertEqual(objs_by_name["Bracket"]["metadata"]["support_type"], "normal(auto)")
                self.assertNotIn("counterbore_hole_bridging", objs_by_name["Bracket"]["metadata"])

                housing_oid = objs_by_name["Housing"]["object_id"]
                bracket_oid = objs_by_name["Bracket"]["object_id"]
                housing_parts = {
                    p["metadata"]["name"]
                    for p in report["parts"]
                    if p["object_id"] == housing_oid
                }
                bracket_parts = {
                    p["metadata"]["name"]
                    for p in report["parts"]
                    if p["object_id"] == bracket_oid
                }
                self.assertEqual(
                    housing_parts,
                    {"Housing", "Housing_Enforcer", "SUP_Drum_1", "SUP_Flange_1", "SUP_Cap_1"},
                )
                self.assertEqual(
                    bracket_parts,
                    {"Bracket", "Bracket_Modifier", "Bracket_Blocker", "SUP_Fin_1"},
                )

    def test_concave_l_shape_nesting_disambiguates_modifier_by_mesh_proximity(self) -> None:
        from threemf_compiler import group_parts_into_assemblies

        # Build an L-shaped mesh from two touching boxes (leg 1: X=[0..10], Y=[0..50]; leg 2: X=[0..50], Y=[0..10])
        v1, f1 = make_box_mesh(0.0, 0.0, 0.0, 10.0, 50.0, 20.0)
        v2, f2 = make_box_mesh(10.0, 0.0, 0.0, 50.0, 10.0, 20.0)
        l_verts = v1 + v2
        l_faces = f1 + [(a + len(v1), b + len(v1), c + len(v1)) for a, b, c in f2]
        l_bracket = MeshPartInput("L_Frame", l_verts, l_faces, {"subtype": "normal_part"})

        # Small block nested inside the concave pocket of L_Frame (X=[25..45], Y=[25..45])
        sv, sf = make_box_mesh(25.0, 25.0, 0.0, 45.0, 45.0, 20.0)
        small_block = MeshPartInput("Nested_Block", sv, sf, {"subtype": "normal_part"})

        # Modifier strictly inside Nested_Block (its AABB overlaps BOTH L_Frame's AABB and Nested_Block's AABB!)
        mv, mf = make_box_mesh(30.0, 30.0, 2.0, 40.0, 40.0, 18.0)
        nested_mod = MeshPartInput("Nested_Mod", mv, mf, {"subtype": "modifier_part", "wall_loops": "5"})

        assemblies = group_parts_into_assemblies([l_bracket, small_block, nested_mod])
        self.assertEqual(len(assemblies), 2)
        by_name = {a.name: [p.name for p in a.parts] for a in assemblies}
        self.assertEqual(by_name["L_Frame"], ["L_Frame"])
        self.assertEqual(by_name["Nested_Block"], ["Nested_Block", "Nested_Mod"])

    def test_bottom_face_blocker_does_not_lift_printable_part_off_bed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "grounded.3mf"
            pv, pf = make_box_mesh(0.0, 0.0, 10.0, 20.0, 20.0, 25.0)
            # Face-thickened blocker straddling the bottom face at Z=10.0 -> Z=[9.8..10.2]
            bv, bf = make_box_mesh(2.0, 2.0, 9.8, 18.0, 18.0, 10.2)
            compile_orca_3mf(
                [
                    MeshPartInput("Body", pv, pf, {"subtype": "normal_part"}),
                    MeshPartInput("Bottom_Blocker", bv, bf, {"subtype": "support_blocker"}),
                ],
                output_path=out_3mf,
            )
            with zipfile.ZipFile(out_3mf, "r") as zf:
                ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
                obj_root = ET.fromstring(zf.read("3D/Objects/object_1.model"))
                mesh_objs = obj_root.findall("m:resources/m:object", ns)
                body_zs = [float(v.attrib["z"]) for v in mesh_objs[0].findall("m:mesh/m:vertices/m:vertex", ns)]
                blocker_zs = [float(v.attrib["z"]) for v in mesh_objs[1].findall("m:mesh/m:vertices/m:vertex", ns)]
                self.assertAlmostEqual(min(body_zs), 0.0, places=4)
                self.assertAlmostEqual(min(blocker_zs), -0.2, places=4)

    def test_explicit_assembly_override_groups_parts_without_leaking_key(self) -> None:
        p1 = MeshPartInput(
            "Base_Plate",
            *make_box_mesh(0.0, 0.0, 0.0, 40.0, 40.0, 4.0),
            {"subtype": "normal_part", "extra_overrides": "assembly=Logo_Sign"},
        )
        p2 = MeshPartInput(
            "Raised_Logo",
            *make_box_mesh(10.0, 10.0, 4.0, 30.0, 30.0, 5.0),
            {"subtype": "normal_part", "extruder": "2", "extra_overrides": "assembly=Logo_Sign"},
        )
        p3 = MeshPartInput(
            "Separate_Clip",
            *make_box_mesh(60.0, 0.0, 0.0, 80.0, 20.0, 8.0),
            {"subtype": "normal_part", "support_type": "tree(auto)"},
        )
        xml_str = build_model_settings_xml([p1, p2, p3])
        root = ET.fromstring(xml_str)
        objs = root.findall("object")
        self.assertEqual(len(objs), 2)
        obj_names = [
            {m.attrib["key"]: m.attrib["value"] for m in o.findall("metadata")}["name"]
            for o in objs
        ]
        self.assertEqual(obj_names, ["Logo_Sign", "Separate_Clip"])
        self.assertEqual(len(objs[0].findall("part")), 2)
        self.assertEqual(len(objs[1].findall("part")), 1)
        # Ensure reserved 'assembly' key is never emitted into XML
        for part in root.findall("object/part"):
            keys = {m.attrib["key"] for m in part.findall("metadata")}
            self.assertNotIn("assembly", keys)
            self.assertNotIn("orca_assembly", keys)

    def test_support_enforcer_auto_enables_support_and_smart_drum_never_disables_parent(self) -> None:
        # 1. Plain part + support_enforcer (no enable_support set anywhere) -> auto enables support
        xml_enforced = build_model_settings_xml(
            [
                MeshPartInput("Body", *make_box_mesh(0, 0, 0, 20, 20, 10), {"subtype": "normal_part"}),
                MeshPartInput(
                    "Face_Enforcer",
                    *make_box_mesh(4, 4, 4, 16, 16, 8),
                    {"subtype": "support_enforcer", "support_type": "tree(manual)"},
                ),
                MeshPartInput(
                    "SUP_Drum_1",
                    *make_box_mesh(2, 2, 0, 8, 8, 4),
                    {"subtype": "normal_part", "enable_support": "0", "orca_support_role": "smart_drum"},
                ),
            ]
        )
        root = ET.fromstring(xml_enforced)
        obj = root.find("object")
        assert obj is not None
        obj_meta = {m.attrib["key"]: m.attrib["value"] for m in obj.findall("metadata")}
        self.assertEqual(obj_meta["enable_support"], "1")
        self.assertEqual(obj_meta["support_type"], "tree(manual)")

        # 2. Plain part + Smart Drum / Anti-Wobble Fin only -> drum/fin does NOT force enable_support="0" on parent
        xml_drum_only = build_model_settings_xml(
            [
                MeshPartInput("Body", *make_box_mesh(0, 0, 0, 20, 20, 10), {"subtype": "normal_part"}),
                MeshPartInput(
                    "SUP_Fin_1",
                    *make_box_mesh(20.4, 8, 0, 30, 10, 8),
                    {"subtype": "normal_part", "enable_support": "0", "orca_support_role": "anti_wobble_fin"},
                ),
            ]
        )
        obj2 = ET.fromstring(xml_drum_only).find("object")
        assert obj2 is not None
        obj2_meta = {m.attrib["key"]: m.attrib["value"] for m in obj2.findall("metadata")}
        self.assertNotIn("enable_support", obj2_meta)

        # 3. Primary part explicitly setting enable_support="0" still overrides enforcer auto-enable
        xml_explicit_off = build_model_settings_xml(
            [
                MeshPartInput(
                    "Body",
                    *make_box_mesh(0, 0, 0, 20, 20, 10),
                    {"subtype": "normal_part", "enable_support": "0"},
                ),
                MeshPartInput(
                    "Face_Enforcer",
                    *make_box_mesh(4, 4, 4, 16, 16, 8),
                    {"subtype": "support_enforcer"},
                ),
            ]
        )
        obj3 = ET.fromstring(xml_explicit_off).find("object")
        assert obj3 is not None
        obj3_meta = {m.attrib["key"]: m.attrib["value"] for m in obj3.findall("metadata")}
        self.assertEqual(obj3_meta["enable_support"], "0")

    def test_unified_bookmarklet_and_non_auto_open_export_flow(self) -> None:
        import ast

        bridge_dir = Path(__file__).resolve().parent

        # 1. Exactly one unified javascript: bookmarklet pointing to /export
        bookmarklet_lines = [
            line.strip()
            for line in (bridge_dir / "bookmarklet.js").read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("javascript:")
        ]
        self.assertEqual(len(bookmarklet_lines), 1)
        bm = bookmarklet_lines[0]
        self.assertIn("http://127.0.0.1:8765", bm)
        self.assertIn("/export?", bm)
        self.assertIn("([wvm])", bm)

        # 2. app.py parses cleanly, defaults SendToOrcaRequest.open_gui to False, and exposes expected routes
        app_src = (bridge_dir / "app.py").read_text(encoding="utf-8")
        tree = ast.parse(app_src)
        send_req_cls = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SendToOrcaRequest"
        )
        open_gui_assign = next(
            stmt
            for stmt in send_req_cls.body
            if isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "open_gui"
        )
        self.assertIsInstance(open_gui_assign.value, ast.Constant)
        self.assertIs(open_gui_assign.value.value, False)

        route_paths: set[str] = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and dec.args and isinstance(dec.args[0], ast.Constant):
                        route_paths.add(str(dec.args[0].value))
        for expected in (
            "/export",
            "/send",
            "/slice",
            "/api/compile",
            "/api/send-to-orca",
            "/api/slice-job/{job_id}",
            "/api/reload/{job_id}",
            "/api/open-orca/{job_id}",
            "/api/job/{job_id}/3mf",
            "/api/job/{job_id}/gcode",
        ):
            self.assertIn(expected, route_paths)

        # 3. slice.html compiles with open_gui: false and provides all four user actions
        slice_html = (bridge_dir / "static" / "slice.html").read_text(encoding="utf-8")
        self.assertIn("open_gui: false", slice_html)
        self.assertNotIn("open_gui: true", slice_html)
        for token in (
            "Open in Orca",
            "Download .3mf",
            "Slice",
            "Reload Latest Microversion",
            "/api/open-orca/",
            "/api/slice-job/",
            "/api/job/",
        ):
            self.assertIn(token, slice_html)


def _make_ascii_stl_solid(name: str, verts: list[tuple[float, float, float]], faces: list[tuple[int, int, int]]) -> str:
    lines = [f"solid {name}"]
    for i0, i1, i2 in faces:
        a, b, c = verts[i0], verts[i1], verts[i2]
        lines.append("  facet normal 0 0 1")
        lines.append("    outer loop")
        lines.append(f"      vertex {a[0]} {a[1]} {a[2]}")
        lines.append(f"      vertex {b[0]} {b[1]} {b[2]}")
        lines.append(f"      vertex {c[0]} {c[1]} {c[2]}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append(f"endsolid {name}")
    return "\n".join(lines)


class TestOrcaBridgeUpgrades(unittest.TestCase):
    def test_id_validation_rejects_path_traversal_and_bad_wvm(self) -> None:
        from onshape_client import validate_onshape_id, validate_onshape_target
        from send_to_orca import parse_onshape_url

        self.assertEqual(validate_onshape_id("abc123_.-Z", "did"), "abc123_.-Z")
        for bad in ("", "../etc", "a/b", "a\\b", "foo..bar", "has space", "id?x=1"):
            with self.assertRaises(ValueError):
                validate_onshape_id(bad, "did")
        with self.assertRaises(ValueError):
            validate_onshape_target("doc1", "x", "w1", "e1")
        with self.assertRaises(ValueError):
            parse_onshape_url("https://cad.onshape.com/documents/..bad/w/w1/e/e1")

    def test_nan_inf_stl_guard_and_endfacet_reset(self) -> None:
        import struct
        from threemf_compiler import _parse_ascii_stl, _parse_binary_stl

        # Binary STL with 1 NaN triangle + 1 valid triangle
        header = b"NaN Test".ljust(80, b" ")
        pack = struct.Struct("<12fH").pack
        bad_tri = pack(0, 0, 1, float("nan"), 0, 0, 1, 0, 0, 0, 1, 0, 0)
        inf_tri = pack(0, 0, 1, float("inf"), 0, 0, 1, 0, 0, 0, 1, 0, 0)
        good_tri = pack(0, 0, 1, 0, 0, 0, 10, 0, 0, 0, 10, 0, 0)
        bin_data = header + struct.pack("<I", 3) + bad_tri + inf_tri + good_tri
        verts, faces = _parse_binary_stl(bin_data, 3)
        self.assertEqual(len(verts), 3)
        self.assertEqual(len(faces), 1)

        # ASCII STL with truncated/NaN facet followed by valid facet
        ascii_text = "\n".join(
            [
                "solid BadAndGood",
                "  facet normal 0 0 1",
                "    outer loop",
                "      vertex nan 0 0",
                "      vertex 1 0 0",
                "      vertex 0 1 0",
                "    endloop",
                "  endfacet",
                "  facet normal 0 0 1",
                "    outer loop",
                "      vertex 1 1 0",
                "      vertex 2 1 0",
                "    endloop",
                "  endfacet",
                "  facet normal 0 0 1",
                "    outer loop",
                "      vertex 0 0 0",
                "      vertex 5 0 0",
                "      vertex 0 5 0",
                "    endloop",
                "  endfacet",
                "endsolid BadAndGood",
            ]
        )
        a_verts, a_faces = _parse_ascii_stl(ascii_text)
        self.assertEqual(len(a_faces), 1)
        self.assertEqual(len(a_verts), 5)

    def test_multi_solid_ascii_stl_and_bulk_export_plus_fallback(self) -> None:
        from onshape_client import OnshapeClient, _StdlibResponse
        from threemf_compiler import parse_multi_solid_ascii_stl

        v1, f1 = make_box_mesh(0, 0, 0, 20, 20, 10)
        v2, f2 = make_box_mesh(30, 0, 0, 50, 20, 15)
        bulk_text = _make_ascii_stl_solid("PartA", v1, f1) + "\n" + _make_ascii_stl_solid("PartB", v2, f2)
        solids = parse_multi_solid_ascii_stl(bulk_text)
        self.assertEqual(len(solids), 2)
        self.assertEqual([s[0] for s in solids], ["PartA", "PartB"])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            client = OnshapeClient(access_key="ak_test", secret_key="sk_test", retry_base_delay=0.0)

            def fake_request(method, path, *, params=None, json=None, headers=None):
                client._increment_api_calls(1)
                if "/parts/d/" in path and not path.endswith("/stl"):
                    import json as _json

                    body = _json.dumps(
                        [
                            {"partId": "P1", "name": "PartA", "bodyType": "solid", "isHidden": False},
                            {"partId": "P2", "name": "PartB", "bodyType": "solid", "isHidden": False},
                            {"partId": "P3", "name": "RefBolt", "bodyType": "solid", "isHidden": False},
                            {"partId": "P4", "name": "HiddenBroken", "bodyType": "solid", "isHidden": True},
                        ]
                    ).encode("utf-8")
                    return _StdlibResponse(200, {}, path, body)
                if path.endswith("/featurescript"):
                    import json as _json

                    # P3 excluded; P4 hidden with broken extra_overrides (must NOT crash!)
                    body = _json.dumps(
                        {
                            "result": {
                                "configs": {
                                    "P1": {"subtype": "normal_part", "wall_loops": 4},
                                    "P2": {"subtype": "normal_part", "extruder": "2"},
                                    "P3": {"subtype": "normal_part", "exclude": "1"},
                                    "P4": {"subtype": "normal_part", "extra_overrides": "broken_no_equals"},
                                },
                                "composites": [],
                                "pauses": [],
                            }
                        }
                    ).encode("utf-8")
                    return _StdlibResponse(200, {}, path, body)
                if "/partstudios/" in path and path.endswith("/stl"):
                    # Verify P3 was excluded BEFORE STL download!
                    assert params is not None
                    self.assertEqual(params["partIds"], "P1,P2")
                    self.assertEqual(params["mode"], "text")
                    return _StdlibResponse(200, {}, path, bulk_text.encode("utf-8"))
                raise AssertionError(f"Unexpected request: {method} {path}")

            client._request = fake_request  # type: ignore[method-assign]
            with patch.object(client, "_try_bulk_gltf_export", return_value=None):
                bundle = client.export_studio_data("doc1", "m", "mv1", "elem1", tmp_dir)
            mid, exported, pauses, excluded, api_calls = bundle
            self.assertEqual(mid, "mv1")
            self.assertTrue(bundle.used_bulk_stl)
            self.assertEqual([p.name for p in exported], ["PartA", "PartB"])
            self.assertEqual(excluded, ["RefBolt"])
            self.assertEqual(pauses, [])
            # 1 (/parts) + 1 (/featurescript) + 1 (bulk /stl) = 3 calls!
            self.assertEqual(api_calls, 3)
            for p in exported:
                self.assertTrue(p.stl_path.exists())
                lv, lf = read_stl_mesh(p.stl_path)
                self.assertEqual(len(lf), 12)

            # Now test transparent fallback when part names collide
            bin_path = tmp_dir / "ref.stl"
            write_binary_stl(bin_path, v1, f1)
            bin_bytes = bin_path.read_bytes()
            per_part_calls: list[str] = []

            def fake_request_dup(method, path, *, params=None, json=None, headers=None):
                client._increment_api_calls(1)
                import json as _json

                if "/parts/d/" in path and not path.endswith("/stl"):
                    return _StdlibResponse(
                        200,
                        {},
                        path,
                        _json.dumps(
                            [
                                {"partId": "P1", "name": "SameName", "bodyType": "solid", "isHidden": False},
                                {"partId": "P2", "name": "SameName", "bodyType": "solid", "isHidden": False},
                            ]
                        ).encode("utf-8"),
                    )
                if path.endswith("/featurescript"):
                    return _StdlibResponse(
                        200,
                        {},
                        path,
                        _json.dumps({"result": {"configs": {}, "composites": [], "pauses": []}}).encode("utf-8"),
                    )
                if "/partid/" in path and path.endswith("/stl"):
                    per_part_calls.append(path)
                    return _StdlibResponse(200, {}, path, bin_bytes)
                raise AssertionError(f"Should not call bulk STL on duplicate names: {path}")

            client._request = fake_request_dup  # type: ignore[method-assign]
            bundle2 = client.export_studio_data("doc1", "m", "mv2", "elem1", tmp_dir / "dup")
            self.assertFalse(bundle2.used_bulk_stl)
            self.assertEqual(len(per_part_calls), 2)
            self.assertEqual(len(bundle2.parts), 2)

    def test_composite_parts_open_and_closed_become_assemblies(self) -> None:
        import json as _json
        from onshape_client import OnshapeClient, _StdlibResponse

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            v1, f1 = make_box_mesh(0, 0, 0, 20, 20, 10)
            v2, f2 = make_box_mesh(0, 0, 10, 20, 20, 14)
            v3, f3 = make_box_mesh(50, 0, 0, 70, 20, 10)
            bin_stl = tmp_dir / "box.stl"
            write_binary_stl(bin_stl, v1, f1)
            bin_bytes = bin_stl.read_bytes()

            client = OnshapeClient(access_key="ak_test", secret_key="sk_test", retry_base_delay=0.0)

            def fake_request(method, path, *, params=None, json=None, headers=None):
                client._increment_api_calls(1)
                if "/parts/d/" in path and not path.endswith("/stl"):
                    return _StdlibResponse(
                        200,
                        {},
                        path,
                        _json.dumps(
                            [
                                {"partId": "S1", "name": "Base", "bodyType": "solid", "isHidden": False},
                                {"partId": "S2", "name": "Inlay", "bodyType": "solid", "isHidden": False},
                                # Closed composite whose constituents aren't in visible solids
                                {"partId": "C_CLOSED", "name": "Closed_Logo", "bodyType": "composite", "isHidden": False},
                            ]
                        ).encode("utf-8"),
                    )
                if path.endswith("/featurescript"):
                    return _StdlibResponse(
                        200,
                        {},
                        path,
                        _json.dumps(
                            {
                                "result": {
                                    "configs": {
                                        "S1": {"subtype": "normal_part", "wall_loops": "4"},
                                        "S2": {"subtype": "normal_part", "extruder": "2"},
                                        "CC1": {"subtype": "normal_part", "extruder": "1"},
                                        "CC2": {"subtype": "normal_part", "extruder": "3"},
                                    },
                                    "composites": [
                                        {
                                            "composite_id": "C_OPEN",
                                            "name": "DualColor_Sign",
                                            "constituent_ids": ["S1", "S2"],
                                            "orca_config": {"enable_support": "1", "plate": "1"},
                                        },
                                        {
                                            "composite_id": "C_CLOSED",
                                            "name": "Closed_Logo",
                                            "constituent_ids": ["CC1", "CC2"],
                                            "orca_config": {"plate": "2"},
                                        },
                                    ],
                                    "pauses": [],
                                }
                            }
                        ).encode("utf-8"),
                    )
                if "/partid/" in path and path.endswith("/stl"):
                    return _StdlibResponse(200, {}, path, bin_bytes)
                raise AssertionError(f"Unexpected: {path}")

            client._request = fake_request  # type: ignore[method-assign]
            with patch.object(client, "_try_bulk_gltf_export", return_value=None):
                bundle = client.export_studio_data("doc1", "m", "mv1", "elem1", tmp_dir)
            by_pid = {p.part_id: p for p in bundle.parts}
            self.assertEqual(set(by_pid.keys()), {"S1", "S2", "CC1", "CC2"})
            # Open composite inherits composite-level config + assembly name
            self.assertEqual(by_pid["S1"].orca_config["orca_assembly"], "DualColor_Sign")
            self.assertEqual(by_pid["S1"].orca_config["enable_support"], "1")
            self.assertEqual(by_pid["S1"].orca_config["wall_loops"], "4")
            self.assertEqual(by_pid["S2"].orca_config["orca_assembly"], "DualColor_Sign")
            self.assertEqual(by_pid["S2"].orca_config["extruder"], "2")
            # Closed composite with distinct constituent configs exports each constituent on plate 2
            self.assertEqual(by_pid["CC1"].orca_config["orca_assembly"], "Closed_Logo")
            self.assertEqual(by_pid["CC1"].orca_config["plate"], "2")
            self.assertEqual(by_pid["CC2"].orca_config["extruder"], "3")

            # Compile into 3MF -> 2 assemblies on 2 plates with dynamic filament_maps
            parts_in = [
                MeshPartInput("Base", v1, f1, by_pid["S1"].orca_config, part_id="S1"),
                MeshPartInput("Inlay", v2, f2, by_pid["S2"].orca_config, part_id="S2"),
                MeshPartInput("Closed_Logo_1", v3, f3, by_pid["CC1"].orca_config, part_id="CC1"),
                MeshPartInput("Closed_Logo_2", v3, f3, by_pid["CC2"].orca_config, part_id="CC2"),
            ]
            out_3mf = tmp_dir / "composites.3mf"
            meta = compile_orca_3mf(parts_in, output_path=out_3mf, bed_size=(180.0, 180.0))
            self.assertEqual(meta["assembly_count"], 2)
            self.assertEqual(meta["plate_count"], 2)
            report = inspect_3mf(out_3mf)
            self.assertEqual(len(report["plates"]), 2)
            self.assertEqual(report["plates"][0]["metadata"]["filament_maps"], "1 2")
            self.assertEqual(report["plates"][1]["metadata"]["filament_maps"], "1 2 3")

    def test_orca_parent_id_overrides_geometric_proximity(self) -> None:
        from threemf_compiler import group_parts_into_assemblies

        part_a = MeshPartInput("Part_A", *make_box_mesh(0, 0, 0, 20, 20, 10), {"subtype": "normal_part"}, part_id="ID_A")
        part_b = MeshPartInput("Part_B", *make_box_mesh(50, 0, 0, 70, 20, 10), {"subtype": "normal_part"}, part_id="ID_B")
        # Drum physically sits right on top of Part_B, but declares orca_parent_id="ID_A"
        drum = MeshPartInput(
            "SUP_Drum",
            *make_box_mesh(52, 2, 0, 68, 18, 8),
            {"subtype": "normal_part", "orca_support_role": "smart_drum", "orca_parent_id": "ID_A"},
            part_id="ID_DRUM",
        )
        asms = group_parts_into_assemblies([part_a, part_b, drum])
        by_name = {a.name: [p.name for p in a.parts] for a in asms}
        self.assertEqual(by_name["Part_A"], ["Part_A", "SUP_Drum"])
        self.assertEqual(by_name["Part_B"], ["Part_B"])

    def test_multi_plate_copies_keep_bed_xy_pauses_and_object_keys(self) -> None:
        from threemf_compiler import PrintPauseInput

        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "advanced.3mf"
            # Plate 1: Part A (3 copies, lifted Z=10..26, extruder=2, seam_position=aligned, scarf, detect_overhang_wall=true)
            p_a = MeshPartInput(
                "Clip_A",
                *make_box_mesh(0, 0, 10, 30, 20, 26),
                {
                    "subtype": "normal_part",
                    "plate": "1",
                    "copies": "3",
                    "extruder": "2",
                    "seam_position": "aligned",
                    "scarf_angle_threshold": "155",
                    "detect_overhang_wall": "true",
                },
                part_id="PID_A",
            )
            # Modifier trying to disable supports with boolean false -> normalized & ignored on <object>
            mod_a = MeshPartInput(
                "Mod_A",
                *make_box_mesh(5, 5, 10, 15, 15, 20),
                {"subtype": "modifier_part", "extra_overrides": "enable_support=false, wall_loops=6"},
                part_id="PID_MOD",
            )
            # Plate 2: Part B with keep_bed_xy=1 at exact positive bed coords X=[10..50], Y=[20..60] -> center (30, 40)
            p_b = MeshPartInput(
                "Jig_B",
                *make_box_mesh(10, 20, 5, 50, 60, 25),
                {
                    "subtype": "normal_part",
                    "plate": "2",
                    "keep_bed_xy": "1",
                },
                part_id="PID_B",
            )
            # Excluded part passed directly to compiler (safety net)
            p_excl = MeshPartInput(
                "Skip_Hardware",
                *make_box_mesh(0, 0, 0, 5, 5, 5),
                {"subtype": "normal_part", "exclude": "1"},
                part_id="PID_SKIP",
            )

            pauses = [
                # Grounded shift for PID_A is -10.0 -> 18.0 - 10.0 + 0.2 = 8.20mm
                PrintPauseInput(owner_id="PID_A", z_mm=18.0, note="Insert M3 nut", mode="at_face", offset_mm=0.2),
                # Duplicate within 0.02mm on same plate -> deduplicated!
                PrintPauseInput(owner_id="PID_A", z_mm=18.21, note="Check fit", mode="at_face", offset_mm=0.0),
                # Plate 2 pause with custom G-code: shift is -5.0 -> 15.0 - 5.0 = 10.00mm
                PrintPauseInput(owner_id="PID_B", z_mm=15.0, note="Swap filament", custom_gcode="M600"),
            ]

            meta = compile_orca_3mf(
                [p_a, mod_a, p_b, p_excl],
                output_path=out_3mf,
                assembly_name="MultiPlate_Job",
                bed_size=(180.0, 180.0),
                pauses=pauses,
            )

            self.assertEqual(meta["plate_count"], 2)
            self.assertEqual(meta["assembly_count"], 2)
            self.assertEqual(meta["excluded_parts"], ["Skip_Hardware"])
            self.assertEqual(len(meta["pauses"]), 2)

            report = inspect_3mf(out_3mf)
            self.assertTrue(report["has_custom_gcode_per_layer"])
            self.assertEqual(report["xml_errors"], [])
            self.assertEqual(len(report["plates"]), 2)

            # Plate 1 has 3 instances of Clip_A (instance_id 0, 1, 2) and filament_maps="1 2"
            p1_insts = report["plates"][0]["model_instances"]
            self.assertEqual(len(p1_insts), 3)
            self.assertEqual([m["instance_id"] for m in p1_insts], ["0", "1", "2"])
            self.assertEqual(report["plates"][0]["metadata"]["filament_maps"], "1 2")

            # Verify Clip_A object metadata: extruder=2, seam_position=aligned, scarf, detect_overhang_wall=1
            objs_by_name = {o["metadata"]["name"]: o["metadata"] for o in report["objects"]}
            self.assertEqual(objs_by_name["Clip_A"]["extruder"], "2")
            self.assertEqual(objs_by_name["Clip_A"]["seam_position"], "aligned")
            self.assertEqual(objs_by_name["Clip_A"]["scarf_angle_threshold"], "155")
            self.assertEqual(objs_by_name["Clip_A"]["detect_overhang_wall"], "1")
            self.assertNotIn("enable_support", objs_by_name["Clip_A"])

            # Verify Jig_B kept exact bed XY center (30.0, 40.0)
            asm_by_name = {a["name"]: a for a in meta["assemblies"]}
            self.assertEqual(asm_by_name["Jig_B"]["plate_xy_mm"], [30.0, 40.0])

            # Verify 3 copies on Plate 1 don't overlap each other (width=30, depth=20)
            inst_pts = [inst["plate_xy_mm"] for inst in asm_by_name["Clip_A"]["instances"]]
            self.assertEqual(len(inst_pts), 3)
            for idx_i in range(len(inst_pts)):
                for idx_j in range(idx_i + 1, len(inst_pts)):
                    dx = abs(inst_pts[idx_i][0] - inst_pts[idx_j][0])
                    dy = abs(inst_pts[idx_i][1] - inst_pts[idx_j][1])
                    self.assertTrue(dx >= 35.9 or dy >= 25.9, f"Copies overlapped: {inst_pts}")

            # Verify pauses XML content (type=1 pause_print + type=4 M600, <custom_gcodes_per_layer>)
            self.assertEqual(len(report["pauses"]), 2)
            pause_p1 = next(p for p in report["pauses"] if p["plate_id"] == "1")
            pause_p2 = next(p for p in report["pauses"] if p["plate_id"] == "2")
            self.assertEqual(pause_p1["top_z"], "8.20")
            self.assertEqual(pause_p1["type"], "1")
            self.assertEqual(pause_p1["gcode"], "pause_print")
            self.assertIn("Insert M3 nut", pause_p1["extra"])
            self.assertIn("Check fit", pause_p1["extra"])
            self.assertEqual(pause_p2["top_z"], "10.00")
            self.assertEqual(pause_p2["type"], "4")
            self.assertEqual(pause_p2["gcode"], "M600")

            # Verify Content_Types includes xml, <custom_gcodes_per_layer> schema, and 4 <build> items
            with zipfile.ZipFile(out_3mf, "r") as zf:
                ct = zf.read("[Content_Types].xml").decode("utf-8")
                self.assertIn('Extension="xml"', ct)
                cg_xml = zf.read("Metadata/custom_gcode_per_layer.xml").decode("utf-8")
                self.assertIn("<custom_gcodes_per_layer>", cg_xml)
                self.assertIn('<mode value="MultiExtruder"/>', cg_xml)
                ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
                root_m = ET.fromstring(zf.read("3D/3dmodel.model"))
                self.assertEqual(len(root_m.findall("m:build/m:item", ns)), 4)

    def test_bed_overflow_records_compiler_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "overflow.3mf"
            huge = MeshPartInput("Huge", *make_box_mesh(0, 0, 0, 220, 50, 10), {"subtype": "normal_part"})
            meta = compile_orca_3mf([huge], output_path=out_3mf, bed_size=(180.0, 180.0))
            self.assertTrue(any("extends outside" in w for w in meta["warnings"]))

    def test_onshape_client_retries_redirect_auth_stripping_gzip_and_401(self) -> None:
        import gzip
        from onshape_client import OnshapeClient, _StdlibResponse, _maybe_decompress_gzip

        # 1. Gzip decompression helper
        raw_payload = b"solid Cube\nendsolid Cube\n"
        gz_payload = gzip.compress(raw_payload)
        self.assertEqual(_maybe_decompress_gzip(gz_payload, {"Content-Encoding": "gzip"}), raw_payload)
        self.assertEqual(_maybe_decompress_gzip(raw_payload, {}), raw_payload)

        # 2. Retries on 429 (with Retry-After) + 503 then succeeds
        client = OnshapeClient(access_key="ak_123456", secret_key="sk_123456", max_retries=3, retry_base_delay=0.0)
        attempts = {"n": 0}
        seen_auths: list[tuple[str, bool]] = []

        def fake_send_once(http_client, method, url, *, params, json_body, headers):
            attempts["n"] += 1
            seen_auths.append((url, "Authorization" in headers))
            if attempts["n"] == 1:
                return _StdlibResponse(429, {"Retry-After": "0"}, url, b"rate limited")
            if attempts["n"] == 2:
                return _StdlibResponse(503, {}, url, b"unavailable")
            if attempts["n"] == 3:
                return _StdlibResponse(
                    307,
                    {"Location": "https://cad-eu.onshape.com/api/v6/redirected"},
                    url,
                    b"",
                )
            if attempts["n"] == 4:
                return _StdlibResponse(
                    307,
                    {"Location": "https://s3.amazonaws.com/bucket/part.stl"},
                    url,
                    b"",
                )
            return _StdlibResponse(200, {}, url, b"STL_OK")

        client._get_pooled_client = lambda: None  # type: ignore[method-assign]
        client._send_once = fake_send_once  # type: ignore[method-assign]
        resp = client._request("GET", "/api/v6/test")
        self.assertEqual(resp.content, b"STL_OK")
        self.assertEqual(attempts["n"], 5)
        self.assertEqual(client.api_call_count, 1)
        # Auth preserved on cad-eu.onshape.com, stripped on s3.amazonaws.com!
        self.assertTrue(seen_auths[3][1])
        self.assertFalse(seen_auths[4][1])

        # 3. 401 actionable error message
        client._send_once = lambda *a, **kw: _StdlibResponse(401, {}, "https://cad.onshape.com/x", b"")  # type: ignore[method-assign]
        with self.assertRaises(RuntimeError) as ctx:
            client._request("GET", "/x")
        self.assertIn("401 Unauthorized", str(ctx.exception))
        self.assertIn("ak_1...", str(ctx.exception))

    def test_drc_arcs_retractions_pauses_and_multi_filament_slice_stats(self) -> None:
        from unittest.mock import patch
        from orca_runner import run_headless_slice

        # Retraction-only moves under M83 and M82 must NOT count as outer walls; G2/G3 arcs MUST count!
        gcode = "\n".join(
            [
                "; total layer number: 4",
                "M83",
                ";LAYER_CHANGE",
                ";Z:0.2",
                ";TYPE:Outer wall",
                "G1 X10 Y10 E-0.8 F2400 ; retraction must not count",
                "G2 X20 Y10 I5 J0 E0.45 F1800",
                "G3 X10 Y10 I-5 J0 E0.45 F1800",
                ";LAYER_CHANGE",
                ";Z:0.4",
                "; PAUSE_PRINT",
                "M600",
                ";LAYER_CHANGE",
                ";Z:0.6",
                "M82",
                "G92 E1.0",
                ";TYPE:Outer wall",
                "G1 X15 Y15 E0.2 ; absolute retraction (dE=-0.8) must not count",
                "G1 X25 Y15 E1.5 ; positive extrusion (dE=+1.3) counts",
                ";LAYER_CHANGE",
                ";Z:0.8",
                "M400 U1",
                "; estimated printing time (normal mode) = 1h 2m 15s",
                "; filament used [g] = 10.50, 4.25",
                "; filament used [mm] = 3500.0, 1500.0",
            ]
        )
        drc = analyze_gcode_drc(gcode)
        self.assertEqual(drc["outer_wall_moves"], 3)  # G2 + G3 + positive G1
        self.assertEqual(len(drc["pause_layers"]), 2)
        self.assertEqual(drc["pause_layers"][0], {"layer": 2, "z_mm": 0.4, "command": "M600"})
        self.assertEqual(drc["pause_layers"][1], {"layer": 4, "z_mm": 0.8, "command": "M400 U1"})

        # Fallback G-code stats: colon layer count + parsed estimated_seconds + summed CSV filaments
        fb_stats = parse_slice_stats("", gcode)
        self.assertEqual(fb_stats["layer_count"], 4)
        self.assertEqual(fb_stats["estimated_seconds"], 3735)
        self.assertEqual(fb_stats["filament_weight_g"], 14.75)
        self.assertEqual(fb_stats["filament_length_m"], 5.0)

        # ElementTree multi-filament slice_info.config summing
        multi_xml = (
            "<config><plate>"
            '<metadata key="index" value="1"/>'
            '<metadata key="prediction" value="1800"/>'
            '<filament id="1" type="PETG" used_g="12.30" used_m="4.10"/>'
            '<filament id="2" type="PLA" used_g="2.70" used_m="0.90"/>'
            "</plate></config>"
        )
        et_stats = parse_slice_stats(multi_xml, gcode, plate_index=1)
        self.assertEqual(et_stats["estimated_seconds"], 1800)
        self.assertEqual(et_stats["filament_weight_g"], 15.0)
        self.assertEqual(et_stats["filament_length_m"], 5.0)
        self.assertEqual(len(et_stats["filaments"]), 2)

        # Multi-plate run_headless_slice passes --slice 0 and ;-joined --load-filaments
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "out"
            dummy_3mf = tmp_dir / "in.3mf"
            dummy_3mf.write_bytes(b"")
            captured_cmd: list[str] = []

            def fake_run(cmd, **kwargs):
                captured_cmd.extend(cmd)
                sliced_path = Path(cmd[cmd.index("--export-3mf") + 1])
                with zipfile.ZipFile(sliced_path, "w") as zf:
                    zf.writestr("Metadata/plate_1.gcode", ";LAYER_CHANGE\n;TYPE:Outer wall\nG1 X1 Y1 E0.5\n")
                    zf.writestr("Metadata/plate_2.gcode", ";LAYER_CHANGE\n;TYPE:Outer wall\nG2 X2 Y2 I1 J0 E0.5\nM601\n")
                    zf.writestr(
                        "Metadata/slice_info.config",
                        "<config>"
                        '<plate><metadata key="index" value="1"/><metadata key="prediction" value="600"/><filament used_g="5.0" used_m="1.5"/></plate>'
                        '<plate><metadata key="index" value="2"/><metadata key="prediction" value="900"/><filament used_g="8.0" used_m="2.5"/></plate>'
                        "</config>",
                    )
                from types import SimpleNamespace

                return SimpleNamespace(returncode=0, stdout="ok", stderr="")

            with patch("orca_runner.subprocess.run", side_effect=fake_run):
                res = run_headless_slice(
                    orca_binary=str(tmp_dir / "orca"),
                    printer_json=str(tmp_dir / "p.json"),
                    process_json=str(tmp_dir / "proc.json"),
                    filament_json=[str(tmp_dir / "f1.json"), str(tmp_dir / "f2.json")],
                    compiled_3mf=dummy_3mf,
                    output_dir=out_dir,
                    plate_count=2,
                )
            self.assertEqual(captured_cmd[captured_cmd.index("--slice") + 1], "0")
            self.assertIn(";", captured_cmd[captured_cmd.index("--load-filaments") + 1])
            self.assertEqual(sorted(res.plates_gcode.keys()), [1, 2])
            self.assertEqual(res.stats["estimated_seconds"], 1500)
            self.assertEqual(res.stats["filament_weight_g"], 13.0)
            self.assertEqual(len(res.drc["pause_layers"]), 1)
            self.assertEqual(res.drc["pause_layers"][0]["plate_id"], 2)

    def test_content_addressed_cache_hit_config_isolation_and_force_reload(self) -> None:
        from onshape_client import ExportedPart, StudioExportBundle
        from send_to_orca import compile_onshape_studio_to_3mf

        with tempfile.TemporaryDirectory() as tmp:
            cache_root = Path(tmp) / "cache"
            export_calls = {"count": 0}

            class TrackingClient:
                def __init__(self) -> None:
                    self.api_call_count = 0

                def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                    self.api_call_count += 1
                    return "mv_same_123"

                def export_studio_data(self, **kwargs) -> StudioExportBundle:
                    export_calls["count"] += 1
                    self.api_call_count += 3
                    out_dir: Path = kwargs["out_dir"]
                    stl = out_dir / "stls" / "01_Box.stl"
                    write_binary_stl(stl, *make_box_mesh(0, 0, 0, 20, 20, 10))
                    return StudioExportBundle(
                        microversion_id=kwargs["wvmid"],
                        parts=[ExportedPart("P1", "Box", stl, {"subtype": "normal_part"})],
                        pauses=[],
                        excluded_names=[],
                        api_calls=3,
                        used_bulk_stl=True,
                    )

            cfg_a = {
                "cache": {"root_dir": str(cache_root)},
                "onshape": {"base_url": "https://cad.onshape.com", "stl_angle_tolerance": 0.08, "stl_chord_tolerance": 0.02},
                "build_plate": {"width_mm": 180, "depth_mm": 180},
            }
            client = TrackingClient()

            # 1. Cold compile -> exports from Onshape
            r1 = compile_onshape_studio_to_3mf(
                did="doc1", wvm="w", wvmid="w1", eid="e1", configuration="Size=Small", cfg=cfg_a, client=client  # type: ignore[arg-type]
            )
            self.assertFalse(r1["cache_hit"])
            self.assertEqual(export_calls["count"], 1)
            self.assertEqual(r1["api_calls"], 4)

            # 2. Same mid & config -> instant cache hit with 1 API call (lock_microversion only!)
            r2 = compile_onshape_studio_to_3mf(
                did="doc1", wvm="w", wvmid="w1", eid="e1", configuration="Size=Small", cfg=cfg_a, client=client, previous_mid="mv_same_123"  # type: ignore[arg-type]
            )
            self.assertTrue(r2["cache_hit"])
            self.assertTrue(r2["unchanged"])
            self.assertEqual(export_calls["count"], 1)
            self.assertEqual(r2["api_calls"], 1)
            self.assertEqual(r2["job_dir"], r1["job_dir"])

            # 3. Different Onshape configuration -> isolated cache dir!
            r3 = compile_onshape_studio_to_3mf(
                did="doc1", wvm="w", wvmid="w1", eid="e1", configuration="Size=Large", cfg=cfg_a, client=client  # type: ignore[arg-type]
            )
            self.assertFalse(r3["cache_hit"])
            self.assertEqual(export_calls["count"], 2)
            self.assertNotEqual(r3["job_dir"], r1["job_dir"])

            # 4. force=True bypasses cache
            r4 = compile_onshape_studio_to_3mf(
                did="doc1", wvm="w", wvmid="w1", eid="e1", configuration="Size=Small", cfg=cfg_a, client=client, force=True  # type: ignore[arg-type]
            )
            self.assertFalse(r4["cache_hit"])
            self.assertEqual(export_calls["count"], 3)

    def test_decode_fs_studio_data_unwraps_configs_composites_and_pauses(self) -> None:
        from onshape_client import decode_fs_studio_data

        def fs_str(v: str) -> dict:
            return {"btType": "BTFSValueString-1422", "value": v}

        def fs_num(v: float) -> dict:
            return {"btType": "BTFSValueNumber-772", "value": v}

        def fs_bool(v: bool) -> dict:
            return {"btType": "BTFSValueBoolean-1195", "value": v}

        def fs_arr(items: list) -> dict:
            return {"btType": "BTFSValueArray-1499", "value": items}

        def fs_map(pairs: dict) -> dict:
            return {
                "btType": "BTFSValueMap-59",
                "value": [
                    {"btType": "BTFSValueMapEntry-2077", "key": fs_str(k), "value": v}
                    for k, v in pairs.items()
                ],
            }

        payload = fs_map(
            {
                "configs": fs_map(
                    {
                        "JHD": fs_map(
                            {
                                "subtype": fs_str("normal_part"),
                                "enable_support": fs_bool(True),
                                "wall_loops": fs_num(4.0),
                                "extra_overrides": fs_str("ironing_type=top"),
                            }
                        )
                    }
                ),
                "composites": fs_arr(
                    [
                        fs_map(
                            {
                                "composite_id": fs_str("CMP1"),
                                "name": fs_str("Sign_Assembly"),
                                "constituent_ids": fs_arr([fs_str("JHD"), fs_str("JHE")]),
                                "orca_config": fs_map({"plate": fs_str("2")}),
                            }
                        )
                    ]
                ),
                "pauses": fs_arr(
                    [
                        fs_map(
                            {
                                "owner_id": fs_str("JHD"),
                                "z_mm": fs_num(12.4),
                                "z_min_mm": fs_num(12.4),
                                "z_max_mm": fs_num(12.4),
                                "note": fs_str("Drop in magnet"),
                                "mode": fs_str("at_face"),
                                "offset_mm": fs_num(0.2),
                                "custom_gcode": fs_str(""),
                            }
                        )
                    ]
                ),
            }
        )

        # Default parse_extra=False preserves raw extra_overrides until visible parts are filtered
        data = decode_fs_studio_data(payload)
        self.assertEqual(data.configs["JHD"]["enable_support"], "1")
        self.assertEqual(data.configs["JHD"]["wall_loops"], "4")
        self.assertEqual(data.configs["JHD"]["extra_overrides"], "ironing_type=top")
        self.assertEqual(len(data.composites), 1)
        self.assertEqual(data.composites[0]["name"], "Sign_Assembly")
        self.assertEqual(data.composites[0]["constituent_ids"], ["JHD", "JHE"])
        self.assertEqual(len(data.pauses), 1)
        self.assertEqual(data.pauses[0].owner_id, "JHD")
        self.assertAlmostEqual(data.pauses[0].z_mm, 12.4)
        self.assertEqual(data.pauses[0].note, "Drop in magnet")

        # Backward-compatible decode_fs_map still returns flat parsed configs
        flat = decode_fs_map(payload)
        self.assertEqual(flat["JHD"]["ironing_type"], "top")
        self.assertNotIn("extra_overrides", flat["JHD"])

    def test_fastapi_runtime_endpoints_csrf_reload_and_streaming(self) -> None:
        try:
            from fastapi.testclient import TestClient
            import app as bridge_app
        except ImportError:
            self.skipTest("fastapi/testclient not installed in this Python interpreter")

        from unittest.mock import patch
        from onshape_client import ExportedPart

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg_file = tmp_dir / "config.yaml"
            cache_root = tmp_dir / "cache"
            cfg_file.write_text(
                "\n".join(
                    [
                        "server:",
                        "  host: '127.0.0.1'",
                        "  port: 8765",
                        "orca:",
                        f"  binary: '{(tmp_dir / 'orca').as_posix()}'",
                        f"  printer_json: '{(tmp_dir / 'p.json').as_posix()}'",
                        f"  process_json: '{(tmp_dir / 'proc.json').as_posix()}'",
                        f"  filament_json: '{(tmp_dir / 'f.json').as_posix()}'",
                        "  arrange: 0",
                        "build_plate:",
                        "  width_mm: 180",
                        "  depth_mm: 180",
                        "cache:",
                        f"  root_dir: '{cache_root.as_posix()}'",
                        "onshape:",
                        "  base_url: 'https://cad.onshape.com'",
                        "  stl_angle_tolerance: 0.08",
                        "  stl_chord_tolerance: 0.02",
                    ]
                ),
                encoding="utf-8",
            )

            orig_cfg_path = bridge_app.CONFIG_PATH
            bridge_app.CONFIG_PATH = cfg_file
            bridge_app._CONFIG_CACHE = None
            bridge_app.JOBS.clear()

            try:
                tc = TestClient(bridge_app.app)

                # 1. Health endpoint
                h = tc.get("/api/health")
                self.assertEqual(h.status_code, 200)
                self.assertEqual(h.json()["status"], "ok")

                # 2. CORS + PNA OPTIONS preflight
                opt = tc.options(
                    "/api/compile",
                    headers={
                        "Origin": "https://cad.onshape.com",
                        "Access-Control-Request-Method": "POST",
                    },
                )
                self.assertIn(opt.status_code, (200, 204))
                self.assertEqual(opt.headers.get("access-control-allow-private-network"), "true")

                # 3. Cross-site CSRF blocked with 403
                bad_origin = tc.post(
                    "/api/compile",
                    json={"did": "d1", "wvm": "w", "wvmid": "w1", "eid": "e1"},
                    headers={"Origin": "https://evil.example"},
                )
                self.assertEqual(bad_origin.status_code, 403)

                bad_sec = tc.post(
                    "/api/compile",
                    json={"did": "d1", "wvm": "w", "wvmid": "w1", "eid": "e1"},
                    headers={"Sec-Fetch-Site": "cross-site"},
                )
                self.assertEqual(bad_sec.status_code, 403)

                # 4. Path-traversal ID returns HTTP 400 (not 500)
                bad_id = tc.post(
                    "/api/compile",
                    json={"did": "../evil", "wvm": "w", "wvmid": "w1", "eid": "e1"},
                )
                self.assertEqual(bad_id.status_code, 400)

                # 5. Compile + smart unchanged reload + multi-plate G-code streaming
                out_3mf = cache_root / "d1" / "e1" / "mv1_hash" / "compiled.3mf"
                compile_orca_3mf(
                    [MeshPartInput("Box", *make_box_mesh(0, 0, 0, 20, 20, 10), {"subtype": "normal_part"}, part_id="P1")],
                    output_path=out_3mf,
                )
                p1_gcode = out_3mf.parent / "plate_1.gcode"
                p2_gcode = out_3mf.parent / "plate_2.gcode"
                p1_gcode.write_text(";PLATE1\nG1 X1 Y1 E0.1\n", encoding="utf-8")
                p2_gcode.write_text(";PLATE2\nG1 X2 Y2 E0.2\n", encoding="utf-8")

                def fake_compile(**kwargs):
                    is_force = bool(kwargs.get("force", False))
                    prev_mid = kwargs.get("previous_mid")
                    return {
                        "microversion_id": "mv1",
                        "job_dir": out_3mf.parent,
                        "compiled_3mf": out_3mf,
                        "compile_meta": {"part_count": 1, "assembly_count": 1, "plate_count": 2},
                        "exported_parts": [ExportedPart("P1", "Box", out_3mf.parent / "box.stl", {"subtype": "normal_part"})],
                        "cache_hit": not is_force and prev_mid == "mv1",
                        "unchanged": not is_force and prev_mid == "mv1",
                        "api_calls": 1 if (not is_force and prev_mid == "mv1") else 4,
                    }

                with patch.object(bridge_app, "compile_onshape_studio_to_3mf", side_effect=fake_compile):
                    comp = tc.post(
                        "/api/compile",
                        json={"did": "d1", "wvm": "w", "wvmid": "w1", "eid": "e1"},
                        headers={"Origin": "https://cad.onshape.com"},
                    )
                    self.assertEqual(comp.status_code, 200)
                    job_id = comp.json()["job_id"]

                    # Unchanged reload returns same job_id with unchanged=True
                    rel = tc.post(f"/api/reload/{job_id}")
                    self.assertEqual(rel.status_code, 200)
                    self.assertTrue(rel.json()["unchanged"])
                    self.assertTrue(rel.json()["cache_hit"])
                    self.assertEqual(rel.json()["job_id"], job_id)

                    # Force reload via query param creates fresh job
                    rel_force = tc.post(f"/api/reload/{job_id}?force=true")
                    self.assertEqual(rel_force.status_code, 200)
                    self.assertFalse(rel_force.json()["unchanged"])
                    self.assertNotEqual(rel_force.json()["job_id"], job_id)

                # Attach plate gcode paths to job & verify streaming ?plate=2
                bridge_app.JOBS[job_id]["gcode_path"] = str(p1_gcode)
                bridge_app.JOBS[job_id]["plates_gcode"] = {"1": str(p1_gcode), "2": str(p2_gcode)}
                gc2 = tc.get(f"/api/job/{job_id}/gcode?plate=2")
                self.assertEqual(gc2.status_code, 200)
                self.assertIn(";PLATE2", gc2.text)

                # Missing compiled .3mf on open-orca returns 404
                out_3mf.unlink()
                open_missing = tc.post(f"/api/open-orca/{job_id}")
                self.assertEqual(open_missing.status_code, 404)
            finally:
                bridge_app.CONFIG_PATH = orig_cfg_path
                bridge_app._CONFIG_CACHE = None
                bridge_app.JOBS.clear()

    def test_multi_plate_world_origin_offsets_and_sparse_plate_remapping(self) -> None:
        from threemf_compiler import plate_world_origin

        # OrcaSlicer PartPlateList grid: cols = ceil(sqrt(total_plates)), stride = 1.2x bed
        self.assertEqual(plate_world_origin(1, (180.0, 180.0), total_plates=2), (0.0, 0.0))
        self.assertEqual(plate_world_origin(2, (180.0, 180.0), total_plates=2), (216.0, 0.0))
        self.assertEqual(plate_world_origin(3, (180.0, 180.0), total_plates=4), (0.0, -216.0))
        self.assertEqual(plate_world_origin(7, (180.0, 180.0), total_plates=7), (0.0, -432.0))

        # Sparse plate=1 and plate=3 should remap cleanly to dense plates 1 and 2:
        # 3dmodel.model <build><item> uses world XY (+216mm for Plate 2),
        # while Metadata/model_settings.config <assemble_item> stays plate-local (90, 90).
        v1, f1 = make_box_mesh(0, 0, 0, 20, 20, 10)
        v2, f2 = make_box_mesh(0, 0, 0, 20, 20, 10)
        parts = [
            MeshPartInput("Base", v1, f1, {"subtype": "normal_part", "plate": "1"}, part_id="P1"),
            MeshPartInput("Lid", v2, f2, {"subtype": "normal_part", "plate": "3"}, part_id="P2"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "multiplate_offset.3mf"
            meta = compile_orca_3mf(parts, output_path=out_3mf, bed_size=(180.0, 180.0))
            self.assertEqual(meta["plate_count"], 2)
            self.assertEqual([p["plate_id"] for p in meta["plates"]], [1, 2])
            # Plate-local reporting stays centered at (90, 90) on both plates
            self.assertEqual(meta["assemblies"][0]["plate_xy_mm"], [90.0, 90.0])
            self.assertEqual(meta["assemblies"][1]["plate_xy_mm"], [90.0, 90.0])

            with zipfile.ZipFile(out_3mf, "r") as zf:
                root_xml = zf.read("3D/3dmodel.model").decode("utf-8")
                ms_xml = zf.read("Metadata/model_settings.config").decode("utf-8")
                ps_data = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
                self.assertEqual(ps_data["from"], "project")
                self.assertEqual(ps_data["printable_area"], ["0x0", "180x0", "180x180", "0x180"])
                self.assertIn("Metadata/slice_info.config", zf.namelist())

            # Plate 1 world item at (90, 90); Plate 2 world item at (90 + 216 = 306, 90)
            self.assertIn('transform="1 0 0 0 1 0 0 0 1 90.00 90.00 0"', root_xml)
            self.assertIn('transform="1 0 0 0 1 0 0 0 1 306.00 90.00 0"', root_xml)
            # <assemble_item> in model_settings.config stays plate-local (90, 90)
            self.assertEqual(ms_xml.count('transform="1 0 0 0 1 0 0 0 1 90.00 90.00 0"'), 2)
            self.assertNotIn("306.00", ms_xml)

        # PrintPlateArrange keep_bed_xy + plate_origin_x on Plate 2 maps relative to Plate 2 center
        v3, f3 = make_box_mesh(200, -10, 0, 220, 10, 10)  # center (210, 0) on plate_origin_x=200 -> local (100, 90)
        parts_origin = [
            MeshPartInput("P1Box", v1, f1, {"subtype": "normal_part", "plate": "1"}, part_id="P1"),
            MeshPartInput(
                "P2Box",
                v3,
                f3,
                {"subtype": "normal_part", "plate": "2", "keep_bed_xy": "1", "plate_origin_x": "200", "plate_origin_y": "0"},
                part_id="P2",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_3mf = Path(tmp) / "multiplate_origin.3mf"
            meta = compile_orca_3mf(parts_origin, output_path=out_3mf, bed_size=(180.0, 180.0))
            self.assertEqual(meta["assemblies"][1]["plate_xy_mm"], [100.0, 90.0])
            self.assertEqual(meta["warnings"], [])

    def test_bulk_stl_handles_duplicate_names_and_spaces_via_aabb_matching(self) -> None:
        from unittest.mock import patch
        from onshape_client import OnshapeClient, StudioFSData

        def _ascii_box(solid_name: str, x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> str:
            verts, faces = make_box_mesh(x0, y0, z0, x1, y1, z1)
            lines = [f"solid {solid_name}"]
            for a, b, c in faces:
                lines.append("  facet normal 0 0 1")
                lines.append("    outer loop")
                for idx in (a, b, c):
                    vx, vy, vz = verts[idx]
                    lines.append(f"      vertex {vx:.4f} {vy:.4f} {vz:.4f}")
                lines.append("    endloop")
                lines.append("  endfacet")
            lines.append(f"endsolid {solid_name}")
            return "\n".join(lines) + "\n"

        # 3 parts: "outer shutter" (sanitized to outer_shutter in STL) + two duplicate "SUP_Drum_1"s
        # Solid order in STL is intentionally reversed vs /parts order!
        bulk_stl = (
            _ascii_box("SUP_Drum_1", 100.0, 0.0, 0.0, 110.0, 10.0, 15.0)
            + _ascii_box("outer_shutter", 0.0, 0.0, 0.0, 40.0, 40.0, 20.0)
            + _ascii_box("SUP_Drum_1", 50.0, 0.0, 0.0, 60.0, 10.0, 12.0)
        ).encode("utf-8")

        client = OnshapeClient(access_key="ak_test", secret_key="sk_test")
        parts_meta = [
            {"partId": "P_SHUTTER", "name": "outer shutter", "bodyType": "solid", "isHidden": False},
            {"partId": "P_DRUM_A", "name": "SUP_Drum_1", "bodyType": "solid", "isHidden": False},
            {"partId": "P_DRUM_B", "name": "SUP_Drum_1", "bodyType": "solid", "isHidden": False},
        ]
        fs_data = StudioFSData(
            configs={
                "P_SHUTTER": {"subtype": "normal_part"},
                "P_DRUM_A": {"subtype": "normal_part", "orca_support_role": "smart_drum", "orca_parent_id": "PARENT_1"},
                "P_DRUM_B": {"subtype": "normal_part", "orca_support_role": "smart_drum", "orca_parent_id": "PARENT_2"},
            },
            bboxes={
                "P_SHUTTER": (0.0, 0.0, 0.0, 40.0, 40.0, 20.0),
                "P_DRUM_A": (50.0, 0.0, 0.0, 60.0, 10.0, 12.0),
                "P_DRUM_B": (100.0, 0.0, 0.0, 110.0, 10.0, 15.0),
            },
        )

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(client, "fetch_studio_parts", return_value=parts_meta), patch.object(
                client, "evaluate_studio_data", return_value=fs_data
            ), patch.object(client, "_try_bulk_gltf_export", return_value=None), patch.object(
                client, "export_studio_bulk_stl", return_value=bulk_stl
            ) as mock_bulk, patch.object(client, "export_part_stl") as mock_single:
                bundle = client.export_studio_data("d1", "m", "m1", "e1", Path(tmp))

            self.assertTrue(bundle.used_bulk_stl)
            mock_bulk.assert_called_once()
            mock_single.assert_not_called()
            by_pid = {p.part_id: p for p in bundle.parts}
            # Verify each duplicate-named drum got its EXACT matching 3D mesh (not swapped!)
            verts_a, _ = read_stl_mesh(by_pid["P_DRUM_A"].stl_path)
            verts_b, _ = read_stl_mesh(by_pid["P_DRUM_B"].stl_path)
            self.assertAlmostEqual(min(v[0] for v in verts_a), 50.0, places=3)
            self.assertAlmostEqual(min(v[0] for v in verts_b), 100.0, places=3)

    def test_bulk_gltf_export_maps_exact_part_ids_in_one_call(self) -> None:
        import base64
        import struct as _struct
        from unittest.mock import patch
        from onshape_client import OnshapeClient, StudioFSData

        # Build a valid glTF 2.0 JSON with embedded base64 buffer in meters (Z-up)
        # containing 3 parts including 2 duplicate-named "SUP_Drum_1" bodies.
        specs_geom = [
            ("P_SHUTTER", "outer shutter", (0.0, 0.0, 0.0, 40.0, 40.0, 20.0)),
            ("P_DRUM_A", "SUP_Drum_1", (50.0, 0.0, 0.0, 60.0, 10.0, 12.0)),
            ("P_DRUM_B", "SUP_Drum_1", (100.0, 0.0, 0.0, 110.0, 10.0, 15.0)),
        ]
        buf = bytearray()
        buffer_views = []
        accessors = []
        meshes = []
        nodes = []

        for idx, (pid, name, bounds) in enumerate(specs_geom):
            verts_mm, faces = make_box_mesh(*bounds)
            # Positions in meters (float32 VEC3)
            pos_off = len(buf)
            for vx, vy, vz in verts_mm:
                buf.extend(_struct.pack("<fff", vx / 1000.0, vy / 1000.0, vz / 1000.0))
            pos_len = len(buf) - pos_off
            pos_bv = len(buffer_views)
            buffer_views.append({"buffer": 0, "byteOffset": pos_off, "byteLength": pos_len})
            pos_acc = len(accessors)
            accessors.append({"bufferView": pos_bv, "componentType": 5126, "count": len(verts_mm), "type": "VEC3"})

            # Indices (uint16 SCALAR), padded to 4-byte boundary
            idx_off = len(buf)
            flat_idx = [i for tri in faces for i in tri]
            buf.extend(_struct.pack(f"<{len(flat_idx)}H", *flat_idx))
            idx_len = len(buf) - idx_off
            while len(buf) % 4 != 0:
                buf.append(0)
            idx_bv = len(buffer_views)
            buffer_views.append({"buffer": 0, "byteOffset": idx_off, "byteLength": idx_len})
            idx_acc = len(accessors)
            accessors.append({"bufferView": idx_bv, "componentType": 5123, "count": len(flat_idx), "type": "SCALAR"})

            meshes.append({"primitives": [{"attributes": {"POSITION": pos_acc}, "indices": idx_acc, "mode": 4}]})
            nodes.append(
                {
                    "name": name,
                    "mesh": idx,
                    "extensions": {"PTC_onshape_metadata": {"id": [pid]}},
                }
            )

        gltf_doc = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0, 1, 2]}],
            "nodes": nodes,
            "meshes": meshes,
            "accessors": accessors,
            "bufferViews": buffer_views,
            "buffers": [
                {
                    "byteLength": len(buf),
                    "uri": "data:application/octet-stream;base64," + base64.b64encode(bytes(buf)).decode("ascii"),
                }
            ],
        }

        client = OnshapeClient(access_key="ak_test", secret_key="sk_test")
        parts_meta = [
            {"partId": "P_SHUTTER", "name": "outer shutter", "bodyType": "solid", "isHidden": False},
            {"partId": "P_DRUM_A", "name": "SUP_Drum_1", "bodyType": "solid", "isHidden": False},
            {"partId": "P_DRUM_B", "name": "SUP_Drum_1", "bodyType": "solid", "isHidden": False},
        ]
        fs_data = StudioFSData(
            configs={
                "P_SHUTTER": {"subtype": "normal_part"},
                "P_DRUM_A": {"subtype": "normal_part", "orca_support_role": "smart_drum", "orca_parent_id": "P_SHUTTER"},
                "P_DRUM_B": {"subtype": "normal_part", "orca_support_role": "smart_drum", "orca_parent_id": "P_SHUTTER"},
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(client, "fetch_studio_parts", return_value=parts_meta), patch.object(
                client, "evaluate_studio_data", return_value=fs_data
            ), patch.object(client, "export_studio_gltf", return_value=gltf_doc) as mock_gltf, patch.object(
                client, "export_studio_bulk_stl"
            ) as mock_bulk_stl, patch.object(client, "export_part_stl") as mock_single:
                bundle = client.export_studio_data("d1", "m", "m1", "e1", Path(tmp))

            self.assertTrue(bundle.used_bulk_stl)
            mock_gltf.assert_called_once()
            mock_bulk_stl.assert_not_called()
            mock_single.assert_not_called()
            by_pid = {p.part_id: p for p in bundle.parts}
            verts_s, _ = read_stl_mesh(by_pid["P_SHUTTER"].stl_path)
            verts_a, _ = read_stl_mesh(by_pid["P_DRUM_A"].stl_path)
            verts_b, _ = read_stl_mesh(by_pid["P_DRUM_B"].stl_path)
            self.assertAlmostEqual(max(v[0] for v in verts_s), 40.0, places=3)
            self.assertAlmostEqual(min(v[0] for v in verts_a), 50.0, places=3)
            self.assertAlmostEqual(min(v[0] for v in verts_b), 100.0, places=3)

    def test_detect_active_orca_presets_parses_conf_with_trailing_data_and_skips_3mf_entries(self) -> None:
        from threemf_compiler import detect_active_orca_presets

        conf_payload = {
            "presets": {
                "machine": "Prusa MINI 0.4 nozzle - greg",
            },
            "orca_presets": [
                {
                    "machine": "(compiled.3mf)",
                    "process": "(compiled.3mf)",
                    "filament": "(compiled.3mf)",
                },
                {
                    "machine": "Prusa MINI 0.4 nozzle - greg",
                    "process": "0.20mm Standard @MINI - Copy",
                    "filament": "PETG MINI GREG",
                    "filament_01": "PLA Support",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            conf_path = Path(tmp) / "OrcaSlicer.conf"
            # OrcaSlicer occasionally leaves trailing data after the root JSON object
            conf_path.write_text(json.dumps(conf_payload, indent=2) + "\n# trailing\n", encoding="utf-8")
            detected = detect_active_orca_presets(conf_path)
            self.assertEqual(detected["printer_settings_id"], "Prusa MINI 0.4 nozzle - greg")
            self.assertEqual(detected["print_settings_id"], "0.20mm Standard @MINI - Copy")
            self.assertEqual(detected["filament_settings_id"], ["PETG MINI GREG", "PLA Support"])

            # Even if presets.machine itself got polluted with a .3mf name, skip it and pick the real entry
            conf_payload["presets"]["machine"] = "Prusa MINI (compiled.3mf)"
            conf_path.write_text(json.dumps(conf_payload), encoding="utf-8")
            detected2 = detect_active_orca_presets(conf_path)
            self.assertEqual(detected2["printer_settings_id"], "Prusa MINI 0.4 nozzle - greg")

    def test_compile_orca_3mf_project_presets_preserves_user_presets_without_printable_area(self) -> None:
        verts, faces = make_box_mesh(0, 0, 0, 20, 20, 10)
        parts = [
            MeshPartInput("P1", verts, faces, {"subtype": "normal_part", "extruder": 1}),
            MeshPartInput("P2", verts, faces, {"subtype": "normal_part", "extruder": 2, "plate": 2}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_with = Path(tmp) / "with_presets.3mf"
            compile_orca_3mf(
                parts,
                output_path=out_with,
                bed_size=(180.0, 180.0),
                project_presets={
                    "printer_settings_id": "Prusa MINI 0.4 nozzle - greg",
                    "print_settings_id": "0.20mm Standard @MINI - Copy",
                    "filament_settings_id": ["PETG MINI GREG"],
                },
            )
            with zipfile.ZipFile(out_with, "r") as zf:
                ps = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
            self.assertEqual(ps["printer_settings_id"], "Prusa MINI 0.4 nozzle - greg")
            self.assertEqual(ps["print_settings_id"], "0.20mm Standard @MINI - Copy")
            # Padded to 2 slots because P2 uses extruder 2
            self.assertEqual(ps["filament_settings_id"], ["PETG MINI GREG", "PETG MINI GREG"])
            self.assertNotIn("printable_area", ps)

            out_without = Path(tmp) / "without_presets.3mf"
            compile_orca_3mf(parts, output_path=out_without, bed_size=(180.0, 180.0))
            with zipfile.ZipFile(out_without, "r") as zf:
                ps2 = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
            self.assertNotIn("printer_settings_id", ps2)
            self.assertEqual(ps2["printable_area"], ["0x0", "180x0", "180x180", "0x180"])


if __name__ == "__main__":
    unittest.main()

