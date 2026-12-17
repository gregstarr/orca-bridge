# Onshape Additive-First FeatureScript Toolkit (FeatureScript 3132)

Paste each `.fs` file into its own Feature Studio tab in Onshape (or keep them in one shared "3D Print Tools" library document and add them to your toolbar).

## Features Overview

| File | Feature Name | Purpose |
| --- | --- | --- |
| `OrcaPartConfig.fs` | **Orca Part Config** | Merge-on-write per-body slicer metadata (`orca_config`) on **Solid or Composite bodies**, thickened parent-bound face modifier/blocker/enforcer/negative shells (`MOD_`, `BLK_`, `ENF_`, `NEG_`), and non-destructive **Print Pause** metadata (`orca_pause`) directly on faces. |
| `PrintPlateArrange.fs` | **Print Plate Arrange** | Rigidly groups primary bodies with Composite Part siblings, `orca_parent_id` companions, modifiers/blockers, and Smart Supports; flips picked planar bottom faces flat onto `Z = 0`; grounds each group independently; shelf-packs centered on the bed; checks XY + Z fit with warnings; and auto-spills overflow onto numbered multi-plate layouts (`Plate 2+`) with merge-on-write `plate` / `keep_bed_xy` tagging. |
| `OrcaSmartSupport.fs` | **Orca Smart Support** | Hybrid CAD + OrcaSlicer **Smart Drum** overhang support generator: same-owner proximity coplanar merging, edge-aware XY clearance + 8-way diagonal obstruction clearance, mid-plane Z-quantization with first-layer height, leak-free boolean cleanup, slatted contact rails, narrow-drum-safe 2-layer base flange, per-body collapse C-slit, rail-safe multi-material interface cap, and automatic `orca_parent_id` + `orca_support_role` tagging. |
| `AntiWobbleFin.fs` | **Anti-Wobble Fin** | Conformal planar, drafted, curved-wall, and windowed-shell-safe side stability buttress: nearest-face anchor matching, multi-part obstruction trimming, floating-fragment deletion, drafted-wall tear-tab probing, leak-free boolean cleanup, 2-layer base flange, and `orca_parent_id` + `orca_support_role` tagging. |
| `CouponCrop.fs` | **Coupon Crop & Print** | Crops a single world-aligned or Mate-Connector-oriented box around any mating feature, patterns it into 3 deterministically named tolerance coupons (`Coupon_-0.05`, `Coupon_0.00`, `Coupon_+0.05`) flat on `Z = 0` with debossed labels, batched 1/2/3 front-edge notches, offset-failure warnings, and optional `exclude="1"` tagging on the kept source part. |

---

## Shared Metadata Contract (`orca_config` & `orca_pause`)

### 1. Merge-on-Write Attribute Stacking (`orca_config`)
`OrcaPartConfig.fs`, `PrintPlateArrange.fs`, and `CouponCrop.fs` read and merge existing `orca_config` attributes before writing back a single consolidated map. Stacking `OrcaPartConfig` on top of an `OrcaSmartSupport` drum, `AntiWobbleFin`, or an earlier `OrcaPartConfig` (for example to change `extruder` or `plate`) preserves prior keys such as `orca_support_role`, `orca_parent_id`, `bottom_shell_layers`, and `sparse_infill_pattern`.

### 2. First-Class Routing & Multi-Material Keys
Available in `OrcaPartConfig.fs` (**Solid / Composite Bodies** mode) and emitted automatically by companion generators:

| Key | Example Values | Meaning |
| --- | --- | --- |
| `subtype` | `normal_part`, `modifier_part`, `negative_part`, `support_blocker`, `support_enforcer` | OrcaSlicer volume role (context-sensitive UI hides object-only and print-override controls on incompatible roles). |
| `orca_parent_id` | Onshape `transientId` | Explicitly binds face shells, Smart Drums, interface caps, base flanges, blockers, and Anti-Wobble Fins to their parent body (eliminating proximity ambiguity). |
| `orca_support_role` | `smart_drum`, `interface_cap`, `base_flange`, `blocker`, `anti_wobble_fin` | Identifies generated CAD support bodies for assembly grouping and `enable_support` protection. |
| `orca_assembly` | `"Gearbox_Housing"` | Groups multiple solid bodies into a single multi-part OrcaSlicer assembly. |
| `exclude` | `"1"` | Skips the part prior to STL download (ideal for reference hardware or kept `CouponCrop` source parts). |
| `plate` | `"1"` .. `"36"` | Routes the part/assembly to a specific build plate (also written automatically by `PrintPlateArrange` multi-plate overflow). |
| `copies` | `"1"` .. `"50"` | Instantiates N copies on the plate in OrcaSlicer without CAD patterning. |
| `keep_bed_xy` | `"1"` | Preserves the exact CAD bed XY coordinates instead of auto-centering on export. |
| `extruder` | `"1"` .. `"16"` | Assigns the part, modifier, or Smart Support interface cap to a specific AMS/MMU extruder slot. |

### 3. Composite Parts Support
- **`OrcaPartConfig.fs`** accepts both `BodyType.SOLID` and `BodyType.COMPOSITE` in **Solid / Composite Bodies** mode. Composite-level `orca_config` merges underneath per-body overrides during export, and constituent solids automatically group into an OrcaSlicer assembly named after the Composite Part.
- **`PrintPlateArrange.fs`** detects both open and closed Composite Parts (`qCompositePartsContaining` / `qContainedInCompositeParts`) and moves all constituent bodies and companions together as a single rigid group.

### 4. Non-Destructive Face Print Pauses (`orca_pause`)
Select **Faces (Print Pause)** in `OrcaPartConfig.fs` to tag one or more faces with `orca_pause` metadata without creating any geometry:
- `note`: Human-readable pause label (e.g., `"Insert M3 hex nuts"`).
- `mode`: `at_face` | `above_face` | `below_face`.
- `offset_mm`: Fine Z adjustment in millimeters (`-5.0` to `+5.0 mm`).
- `custom_gcode`: Optional custom G-code override (defaults to standard OrcaSlicer `pause_print` when blank).

Tagged pause faces are highlighted in orange in the Onshape viewport and compiled into `Metadata/custom_gcode_per_layer.xml` at the exact post-grounding layer height.

### 5. Multi-Plate Arrangement (`PrintPlateArrange.fs`)
When **Auto-pack parts in XY grid** and **Auto-split overflow onto multiple plates** are enabled:
- Rigid groups are sorted by descending depth/area and packed centered on Plate 1 (`180×180`, `250×250`, `256×256`, or custom XYZ bounds).
- Overflowing groups automatically spill onto Plate 2, Plate 3, ... spaced visually in `+X` by `bedWidth + 30 mm` with numbered wire bed outlines (which are `wire` bodies and ignored during STL export).
- Each group's primary body receives merge-on-write `"plate": "<N>"` (and `"keep_bed_xy": "1"` when **Preserve exact bed XY** is checked).
- Any XY or Z-height overflow emits a `reportFeatureWarning`.
