FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * OrcaPartConfig (v2.0 — Merge-on-Write, Routing Keys, Composite Parts & Face Print Pauses)
 * Attaches non-destructive per-body Orca Slicer metadata ("orca_config") to solid or
 * composite bodies (merging cleanly with any prior attributes), thickens selected faces
 * into named parent-bound modifier/blocker/enforcer/negative shells, OR attaches
 * non-destructive Print Pause metadata ("orca_pause") directly to faces.
 */

export enum OrcaTargetMode
{
    annotation { "Name" : "Solid / Composite Bodies" }
    SOLID_BODIES,
    annotation { "Name" : "Faces (Modifier Shell)" }
    FACES_AS_SHELL,
    annotation { "Name" : "Faces (Print Pause)" }
    FACES_PAUSE
}

export enum OrcaPartSubtype
{
    annotation { "Name" : "Normal Part" }
    NORMAL_PART,
    annotation { "Name" : "Modifier Volume" }
    MODIFIER_PART,
    annotation { "Name" : "Negative Volume" }
    NEGATIVE_PART,
    annotation { "Name" : "Support Blocker" }
    SUPPORT_BLOCKER,
    annotation { "Name" : "Support Enforcer" }
    SUPPORT_ENFORCER
}

export enum OrcaFaceRole
{
    annotation { "Name" : "Modifier Volume" }
    MODIFIER_PART,
    annotation { "Name" : "Support Blocker" }
    SUPPORT_BLOCKER,
    annotation { "Name" : "Support Enforcer" }
    SUPPORT_ENFORCER,
    annotation { "Name" : "Negative Volume" }
    NEGATIVE_PART
}

export enum OrcaPauseMode
{
    annotation { "Name" : "At Face" }
    AT_FACE,
    annotation { "Name" : "Above Face" }
    ABOVE_FACE,
    annotation { "Name" : "Below Face" }
    BELOW_FACE
}

export enum OrcaSupportType
{
    annotation { "Name" : "Normal (Auto)" }
    NORMAL_AUTO,
    annotation { "Name" : "Tree (Auto)" }
    TREE_AUTO,
    annotation { "Name" : "Normal (Manual)" }
    NORMAL_MANUAL,
    annotation { "Name" : "Tree (Manual)" }
    TREE_MANUAL
}

export enum OrcaCounterboreBridging
{
    annotation { "Name" : "None" }
    NONE,
    annotation { "Name" : "Partially Bridged" }
    PARTIALLY_BRIDGED,
    annotation { "Name" : "Sacrificial Layer" }
    SACRIFICIAL_LAYER
}

const SUBTYPE_MAP = {
    (OrcaPartSubtype.NORMAL_PART) : "normal_part",
    (OrcaPartSubtype.MODIFIER_PART) : "modifier_part",
    (OrcaPartSubtype.NEGATIVE_PART) : "negative_part",
    (OrcaPartSubtype.SUPPORT_BLOCKER) : "support_blocker",
    (OrcaPartSubtype.SUPPORT_ENFORCER) : "support_enforcer"
};

const FACE_ROLE_MAP = {
    (OrcaFaceRole.MODIFIER_PART) : "modifier_part",
    (OrcaFaceRole.SUPPORT_BLOCKER) : "support_blocker",
    (OrcaFaceRole.SUPPORT_ENFORCER) : "support_enforcer",
    (OrcaFaceRole.NEGATIVE_PART) : "negative_part"
};

const FACE_ROLE_PREFIX = {
    (OrcaFaceRole.MODIFIER_PART) : "MOD_",
    (OrcaFaceRole.SUPPORT_BLOCKER) : "BLK_",
    (OrcaFaceRole.SUPPORT_ENFORCER) : "ENF_",
    (OrcaFaceRole.NEGATIVE_PART) : "NEG_"
};

const PAUSE_MODE_MAP = {
    (OrcaPauseMode.AT_FACE) : "at_face",
    (OrcaPauseMode.ABOVE_FACE) : "above_face",
    (OrcaPauseMode.BELOW_FACE) : "below_face"
};

const SUPPORT_TYPE_MAP = {
    (OrcaSupportType.NORMAL_AUTO) : "normal(auto)",
    (OrcaSupportType.TREE_AUTO) : "tree(auto)",
    (OrcaSupportType.NORMAL_MANUAL) : "normal(manual)",
    (OrcaSupportType.TREE_MANUAL) : "tree(manual)"
};

const COUNTERBORE_BRIDGING_MAP = {
    (OrcaCounterboreBridging.NONE) : "none",
    (OrcaCounterboreBridging.PARTIALLY_BRIDGED) : "partiallybridge",
    (OrcaCounterboreBridging.SACRIFICIAL_LAYER) : "sacrificiallayer"
};

const SHELL_THICKNESS_BOUNDS = {
    (millimeter) : [0.1, 0.4, 5.0]
} as LengthBoundSpec;

const PAUSE_OFFSET_BOUNDS = {
    (millimeter) : [-5.0, 0.0, 5.0]
} as LengthBoundSpec;

const WALL_LOOPS_BOUNDS = {
    (unitless) : [1, 4, 20]
} as IntegerBoundSpec;

const INFILL_PCT_BOUNDS = {
    (unitless) : [0, 25, 100]
} as IntegerBoundSpec;

const PLATE_BOUNDS = {
    (unitless) : [1, 1, 36]
} as IntegerBoundSpec;

const COPIES_BOUNDS = {
    (unitless) : [1, 1, 50]
} as IntegerBoundSpec;

const EXTRUDER_BOUNDS = {
    (unitless) : [1, 1, 16]
} as IntegerBoundSpec;

/**
 * Read all existing `orca_config` attributes on each body, merge them in order,
 * overlay `newCfg`, and write back a single consolidated attribute.
 */
function mergeAndSetOrcaConfig(context is Context, bodyQ is Query, newCfg is map)
{
    var bodies = evaluateQuery(context, bodyQ);
    for (var b in bodies)
    {
        var merged = {};
        var existing = getAttributes(context, {
            "entities" : b,
            "name" : "orca_config"
        });
        for (var attr in existing)
        {
            if (attr is map)
            {
                for (var entry in attr)
                {
                    merged[entry.key] = entry.value;
                }
            }
        }
        for (var entry in newCfg)
        {
            if (entry.key == "extra_overrides" &&
                merged["extra_overrides"] is string &&
                merged["extra_overrides"] != "" &&
                entry.value is string &&
                entry.value != "")
            {
                merged["extra_overrides"] = merged["extra_overrides"] ~ ", " ~ entry.value;
            }
            else
            {
                merged[entry.key] = entry.value;
            }
        }
        setAttribute(context, {
            "entities" : b,
            "name" : "orca_config",
            "attribute" : merged
        });
    }
}

annotation { "Feature Type Name" : "Orca Part Config" }
export const orcaPartConfig = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Target Mode", "Default" : OrcaTargetMode.SOLID_BODIES, "UIHint" : UIHint.HORIZONTAL_ENUM }
        definition.targetMode is OrcaTargetMode;

        if (definition.targetMode == OrcaTargetMode.SOLID_BODIES)
        {
            annotation { "Name" : "Target solid / composite bodies", "Filter" : EntityType.BODY && (BodyType.SOLID || BodyType.COMPOSITE) }
            definition.parts is Query;

            annotation { "Name" : "Part Role (subtype)", "Default" : OrcaPartSubtype.NORMAL_PART }
            definition.subtype is OrcaPartSubtype;
        }
        else if (definition.targetMode == OrcaTargetMode.FACES_AS_SHELL)
        {
            annotation { "Name" : "Target faces", "Filter" : EntityType.FACE }
            definition.faces is Query;

            annotation { "Name" : "Face Shell Role", "Default" : OrcaFaceRole.MODIFIER_PART }
            definition.faceRole is OrcaFaceRole;

            annotation { "Name" : "Shell Thickness (straddles face)" }
            isLength(definition.shellThickness, SHELL_THICKNESS_BOUNDS);
        }
        else if (definition.targetMode == OrcaTargetMode.FACES_PAUSE)
        {
            annotation { "Name" : "Pause faces", "Filter" : EntityType.FACE }
            definition.pauseFaces is Query;

            annotation { "Name" : "Pause Note", "Default" : "Print pause" }
            definition.pauseNote is string;

            annotation { "Name" : "Pause Height Mode", "Default" : OrcaPauseMode.AT_FACE }
            definition.pauseMode is OrcaPauseMode;

            annotation { "Name" : "Z Offset" }
            isLength(definition.pauseOffset, PAUSE_OFFSET_BOUNDS);

            annotation { "Name" : "Custom G-code (optional)", "Default" : "" }
            definition.pauseCustomGcode is string;

            annotation { "Name" : "Highlight pause faces", "Default" : true }
            definition.showDebug is boolean;
        }

        if (definition.targetMode == OrcaTargetMode.SOLID_BODIES || definition.targetMode == OrcaTargetMode.FACES_AS_SHELL)
        {
            if ((definition.targetMode == OrcaTargetMode.SOLID_BODIES &&
                    (definition.subtype == OrcaPartSubtype.NORMAL_PART || definition.subtype == OrcaPartSubtype.MODIFIER_PART)) ||
                (definition.targetMode == OrcaTargetMode.FACES_AS_SHELL &&
                    definition.faceRole == OrcaFaceRole.MODIFIER_PART))
            {
                // 1. Wall Loops
                annotation { "Name" : "Override Wall Loops", "Default" : false }
                definition.overrideWallLoops is boolean;
                if (definition.overrideWallLoops)
                {
                    annotation { "Name" : "Wall Loops" }
                    isInteger(definition.wallLoops, WALL_LOOPS_BOUNDS);
                }

                // 2. Sparse Infill Density
                annotation { "Name" : "Override Infill Density", "Default" : false }
                definition.overrideInfillDensity is boolean;
                if (definition.overrideInfillDensity)
                {
                    annotation { "Name" : "Infill Density (%)" }
                    isInteger(definition.infillDensityPct, INFILL_PCT_BOUNDS);
                }

                // 3. Enable Support
                annotation { "Name" : "Override Auto Support", "Default" : false }
                definition.overrideEnableSupport is boolean;
                if (definition.overrideEnableSupport)
                {
                    annotation { "Name" : "Enable Support", "Default" : false }
                    definition.enableSupport is boolean;
                }

                // 4. Extruder Slot
                annotation { "Name" : "Override Extruder", "Default" : false }
                definition.overrideExtruder is boolean;
                if (definition.overrideExtruder)
                {
                    annotation { "Name" : "Extruder Slot" }
                    isInteger(definition.extruder, EXTRUDER_BOUNDS);
                }
            }

            if (definition.targetMode == OrcaTargetMode.SOLID_BODIES && definition.subtype == OrcaPartSubtype.NORMAL_PART)
            {
                // 5. Support Type (Object-level in OrcaSlicer)
                annotation { "Name" : "Override Support Type", "Default" : false }
                definition.overrideSupportType is boolean;
                if (definition.overrideSupportType)
                {
                    annotation { "Name" : "Support Type", "Default" : OrcaSupportType.TREE_MANUAL }
                    definition.supportType is OrcaSupportType;
                }

                // 6. Bridge Counterbore Holes (Object-level in OrcaSlicer)
                annotation { "Name" : "Override Bridge Counterbore Holes", "Default" : false }
                definition.overrideCounterboreBridging is boolean;
                if (definition.overrideCounterboreBridging)
                {
                    annotation { "Name" : "Bridge Counterbore Holes", "Default" : OrcaCounterboreBridging.PARTIALLY_BRIDGED }
                    definition.counterboreBridging is OrcaCounterboreBridging;
                }
            }

            // First-class routing keys (SOLID_BODIES mode)
            if (definition.targetMode == OrcaTargetMode.SOLID_BODIES)
            {
                annotation { "Group Name" : "Export & plate routing", "Collapsed By Default" : true }
                {
                    if (definition.subtype == OrcaPartSubtype.NORMAL_PART)
                    {
                        annotation { "Name" : "Exclude from Export", "Default" : false }
                        definition.exclude is boolean;

                        annotation { "Name" : "Override Plate Number", "Default" : false }
                        definition.overridePlate is boolean;
                        if (definition.overridePlate)
                        {
                            annotation { "Name" : "Plate Number" }
                            isInteger(definition.plate, PLATE_BOUNDS);
                        }

                        annotation { "Name" : "Override Copy Count", "Default" : false }
                        definition.overrideCopies is boolean;
                        if (definition.overrideCopies)
                        {
                            annotation { "Name" : "Copies" }
                            isInteger(definition.copies, COPIES_BOUNDS);
                        }

                        annotation { "Name" : "Keep Exact Bed XY", "Default" : false }
                        definition.keepBedXY is boolean;
                    }

                    annotation { "Name" : "Assembly Group Name", "Default" : "" }
                    definition.assembly is string;
                }
            }

            // Freeform escape hatch for any other Orca model_settings.config key=value overrides
            // Example: fuzzy_skin=outside, ironing_type=top, support_style=tree_organic
            annotation { "Name" : "Extra Overrides (key=value, ...)", "Default" : "" }
            definition.extraOverrides is string;
        }
    }
    {
        // =====================================================================
        // MODE 3: FACES_PAUSE — Non-destructive Print Pause Metadata on Faces
        // =====================================================================
        if (definition.targetMode == OrcaTargetMode.FACES_PAUSE)
        {
            if (isQueryEmpty(context, definition.pauseFaces))
            {
                throw regenError("Select at least one face for the print pause.", ["pauseFaces"]);
            }

            var pauseAttr = {
                "note" : (definition.pauseNote is string && definition.pauseNote != "") ? definition.pauseNote : "Print pause",
                "mode" : PAUSE_MODE_MAP[definition.pauseMode],
                "offset_mm" : roundToPrecision(definition.pauseOffset / millimeter, 4),
                "custom_gcode" : (definition.pauseCustomGcode is string) ? definition.pauseCustomGcode : ""
            };

            var pauseFaceList = evaluateQuery(context, definition.pauseFaces);
            for (var f in pauseFaceList)
            {
                var mergedPause = {};
                var existingPauses = getAttributes(context, {
                    "entities" : f,
                    "name" : "orca_pause"
                });
                for (var attr in existingPauses)
                {
                    if (attr is map)
                    {
                        for (var entry in attr)
                        {
                            mergedPause[entry.key] = entry.value;
                        }
                    }
                }
                for (var entry in pauseAttr)
                {
                    mergedPause[entry.key] = entry.value;
                }
                setAttribute(context, {
                    "entities" : f,
                    "name" : "orca_pause",
                    "attribute" : mergedPause
                });
            }

            if (definition.showDebug)
            {
                addDebugEntities(context, definition.pauseFaces, DebugColor.ORANGE);
            }

            reportFeatureInfo(
                context,
                id,
                "Tagged " ~ size(pauseFaceList) ~ " pause face(s) [" ~ pauseAttr["mode"] ~ ", " ~ pauseAttr["offset_mm"] ~ " mm]: " ~ pauseAttr["note"]
            );
            return;
        }

        // =====================================================================
        // MODE 1 & 2: SOLID_BODIES or FACES_AS_SHELL
        // =====================================================================
        var isFaceMode = (definition.targetMode == OrcaTargetMode.FACES_AS_SHELL);
        var isNormalSolid = (!isFaceMode && definition.subtype == OrcaPartSubtype.NORMAL_PART);
        var allowPrintOverrides =
            (!isFaceMode && (definition.subtype == OrcaPartSubtype.NORMAL_PART || definition.subtype == OrcaPartSubtype.MODIFIER_PART)) ||
            (isFaceMode && definition.faceRole == OrcaFaceRole.MODIFIER_PART);

        var subtypeStr = isFaceMode
            ? FACE_ROLE_MAP[definition.faceRole]
            : SUBTYPE_MAP[definition.subtype];

        var configMap = {
            "subtype" : subtypeStr
        };

        if (allowPrintOverrides)
        {
            if (definition.overrideWallLoops == true)
            {
                configMap["wall_loops"] = toString(definition.wallLoops);
            }
            if (definition.overrideInfillDensity == true)
            {
                configMap["sparse_infill_density"] = toString(definition.infillDensityPct) ~ "%";
            }
            if (definition.overrideEnableSupport == true)
            {
                configMap["enable_support"] = (definition.enableSupport == true) ? "1" : "0";
            }
            if (definition.overrideExtruder == true)
            {
                configMap["extruder"] = toString(definition.extruder);
            }
        }

        if (isNormalSolid)
        {
            if (definition.overrideSupportType == true)
            {
                configMap["support_type"] = SUPPORT_TYPE_MAP[definition.supportType];
            }
            if (definition.overrideCounterboreBridging == true)
            {
                configMap["counterbore_hole_bridging"] = COUNTERBORE_BRIDGING_MAP[definition.counterboreBridging];
            }
            if (definition.exclude == true)
            {
                configMap["exclude"] = "1";
            }
            if (definition.overridePlate == true)
            {
                configMap["plate"] = toString(definition.plate);
            }
            if (definition.overrideCopies == true)
            {
                configMap["copies"] = toString(definition.copies);
            }
            if (definition.keepBedXY == true)
            {
                configMap["keep_bed_xy"] = "1";
            }
        }

        if (!isFaceMode && definition.assembly is string && definition.assembly != "")
        {
            configMap["orca_assembly"] = definition.assembly;
        }

        if (definition.extraOverrides is string && definition.extraOverrides != "")
        {
            configMap["extra_overrides"] = definition.extraOverrides;
        }

        var targetBodies = qNothing();

        if (isFaceMode)
        {
            if (isQueryEmpty(context, definition.faces))
            {
                throw regenError("Select at least one face to create a modifier shell.", ["faces"]);
            }

            var selectedFaces = evaluateQuery(context, definition.faces);
            // Group faces by unique solid owner body so each thickened shell receives its exact orca_parent_id
            var ownerGroups = [];
            var ownerIndexByKey = {};

            for (var f in selectedFaces)
            {
                var ownerSolids = evaluateQuery(context, qBodyType(qOwnerBody(f), BodyType.SOLID));
                var ownerTid = "";
                if (size(ownerSolids) == 1)
                {
                    var tidList = transientQueriesToStrings([ownerSolids[0]]);
                    if (size(tidList) > 0)
                    {
                        ownerTid = tidList[0];
                    }
                }
                var grpIdx = ownerIndexByKey[ownerTid];
                if (grpIdx == undefined)
                {
                    ownerIndexByKey[ownerTid] = size(ownerGroups);
                    ownerGroups = append(ownerGroups, {
                        "parentId" : ownerTid,
                        "faces" : [f]
                    });
                }
                else
                {
                    ownerGroups[grpIdx].faces = append(ownerGroups[grpIdx].faces, f);
                }
            }

            var halfT = definition.shellThickness / 2;
            var namePrefix = FACE_ROLE_PREFIX[definition.faceRole];
            var shellCounter = 0;
            for (var eb in evaluateQuery(context, qHasAttribute(qAllModifiableSolidBodies(), "orca_config")))
            {
                var ebAttrs = getAttributes(context, { "entities" : eb, "name" : "orca_config" });
                if (size(ebAttrs) > 0)
                {
                    var lastCfg = ebAttrs[size(ebAttrs) - 1];
                    if (lastCfg is map && lastCfg["subtype"] == subtypeStr)
                    {
                        shellCounter += 1;
                    }
                }
            }
            var allCreated = [];

            for (var gIdx = 0; gIdx < size(ownerGroups); gIdx += 1)
            {
                var grp = ownerGroups[gIdx];
                var thId = (size(ownerGroups) == 1) ? (id + "faceShell") : (id + ("faceShell_" ~ gIdx));
                opThicken(context, thId, {
                    "entities" : qUnion(grp.faces),
                    "thickness1" : halfT,
                    "thickness2" : halfT
                });
                var createdBodies = evaluateQuery(context, qCreatedBy(thId, EntityType.BODY));
                var bodyCfg = configMap;
                if (grp.parentId != "")
                {
                    bodyCfg["orca_parent_id"] = grp.parentId;
                }
                for (var cb in createdBodies)
                {
                    shellCounter += 1;
                    mergeAndSetOrcaConfig(context, cb, bodyCfg);
                    setProperty(context, {
                        "entities" : cb,
                        "propertyType" : PropertyType.NAME,
                        "value" : namePrefix ~ shellCounter
                    });
                    allCreated = append(allCreated, cb);
                }
            }

            if (size(allCreated) > 0)
            {
                targetBodies = qUnion(allCreated);
            }
        }
        else
        {
            if (isQueryEmpty(context, definition.parts))
            {
                throw regenError("Select at least one solid or composite body.", ["parts"]);
            }
            targetBodies = definition.parts;
            mergeAndSetOrcaConfig(context, targetBodies, configMap);
        }

        // Visual cue in Print_Prep so modifier/blocker/enforcer/negative volumes stay translucent
        if (!isQueryEmpty(context, targetBodies))
        {
            if (subtypeStr == "modifier_part")
            {
                setProperty(context, {
                    "entities" : targetBodies,
                    "propertyType" : PropertyType.APPEARANCE,
                    "value" : color(0.95, 0.55, 0.12, 0.35)
                });
            }
            else if (subtypeStr == "support_blocker")
            {
                setProperty(context, {
                    "entities" : targetBodies,
                    "propertyType" : PropertyType.APPEARANCE,
                    "value" : color(0.86, 0.22, 0.22, 0.30)
                });
            }
            else if (subtypeStr == "support_enforcer")
            {
                setProperty(context, {
                    "entities" : targetBodies,
                    "propertyType" : PropertyType.APPEARANCE,
                    "value" : color(0.16, 0.72, 0.42, 0.30)
                });
            }
            else if (subtypeStr == "negative_part")
            {
                setProperty(context, {
                    "entities" : targetBodies,
                    "propertyType" : PropertyType.APPEARANCE,
                    "value" : color(0.45, 0.45, 0.55, 0.30)
                });
            }
        }
    });
