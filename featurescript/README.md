# Onshape Additive-First FeatureScript Toolkit (FeatureScript 3132)

Paste each `.fs` file into its own Feature Studio tab in Onshape (or keep them in one shared "3D Print Tools" library document and add them to your toolbar).

| File | Feature Name | Purpose |
| --- | --- | --- |
| `OrcaPartConfig.fs` | **Orca Part Config** | Tag solid bodies **or** thicken selected faces into thin modifier/blocker/enforcer shells with walls, infill %, auto-support, and freeform `key=value` Orca overrides. |
| `PrintPlateArrange.fs` | **Print Plate Arrange** | Pick up to one bottom face **per part** to flip each part independently flat onto `Z = 0`, auto-pack multiple parts on your bed (Prusa MINI 180×180 preset included), and draw a non-exported wire bed outline. |
| `OrcaSmartSupport.fs` | **Orca Smart Support** | Hybrid CAD + OrcaSlicer **Smart Drum** overhang support generator: edge-aware XY clearance, mid-plane Z-quantization with first-layer height, obstruction trimming, post-trim free edge offset, configurable slatted rails, 2-layer base flange (bed or shelf) with hollow bottom, collapse C-slit, optional multi-material interface cap & conformal `support_blocker`, delegated to Orca Lightning infill. |
| `AntiWobbleFin.fs` | **Anti-Wobble Fin** | Conformal curved-wall, cylindrical, and windowed-shell-safe side stability buttress with exact XY clearance, optional maximum height limit, wall-verified snap-off micro tear-tabs, and optional 2-layer base flange. |
| `CouponCrop.fs` | **Coupon Crop & Print** | Crop a box around any mating feature and generate 3 stepped tolerance coupons (`-step`, `0`, `+step`) flat on `Z = 0` with debossed labels and 1/2/3 tactile front-edge notches. |

*Note:* The bed outline wires from `PrintPlateArrange.fs` are `wire` bodies, so `orca_bridge` automatically ignores them when exporting solid parts to OrcaSlicer.
