"""Offline stdlib unit tests for OrcaBridge MVP (unittest & pytest compatible).

Run with:
  python3 -m unittest test_bridge.py -v
  # or: pytest -v
"""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest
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

            # Verify OPC archive layout and parse every XML entry
            expected_entries = {
                "[Content_Types].xml",
                "_rels/.rels",
                "3D/3dmodel.model",
                "3D/_rels/3dmodel.model.rels",
                "3D/Objects/object_1.model",
                "Metadata/model_settings.config",
            }
            with zipfile.ZipFile(out_3mf, "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(names, expected_entries)
                for entry in expected_entries:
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
            self.assertEqual(report["entry_count"], 6)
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


if __name__ == "__main__":
    unittest.main()
