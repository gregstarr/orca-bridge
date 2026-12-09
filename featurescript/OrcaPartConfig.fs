FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * OrcaPartConfig (v1.1 — Hybrid + Face-Bound Slicer Metadata)
 * Attaches non-destructive per-body Orca Slicer metadata ("orca_config") to solid bodies
 * OR thickens selected faces into thin solid modifier/blocker/enforcer shells so settings
 * like fuzzy skin, ironing, seam zones, or support blockers stay parametrically bound to
 * Onshape faces across CAD revisions.
 */

export enum OrcaTargetMode
{
    annotation { "Name" : "Solid Bodies" }
    SOLID_BODIES,
    annotation { "Name" : "Faces (Create Modifier Shell)" }
    FACES_AS_SHELL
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

annotation { "Feature Type Name" : "Orca Part Config" }
export const orcaPartConfig = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Target Mode", "Default" : OrcaTargetMode.SOLID_BODIES, "UIHint" : UIHint.HORIZONTAL_ENUM }
        definition.targetMode is OrcaTargetMode;

        if (definition.targetMode == OrcaTargetMode.SOLID_BODIES)
        {
            annotation { "Name" : "Target solid bodies", "Filter" : EntityType.BODY && BodyType.SOLID }
            definition.parts is Query;

            annotation { "Name" : "Part Role (subtype)", "Default" : OrcaPartSubtype.NORMAL_PART }
            definition.subtype is OrcaPartSubtype;
        }
        else
        {
            annotation { "Name" : "Target faces", "Filter" : EntityType.FACE }
            definition.faces is Query;

            annotation { "Name" : "Face Shell Role", "Default" : OrcaFaceRole.MODIFIER_PART }
            definition.faceRole is OrcaFaceRole;

            annotation { "Name" : "Shell Thickness (straddles face)" }
            isLength(definition.shellThickness, SHELL_THICKNESS_BOUNDS);
        }

        // 1. Wall Loops
        annotation { "Name" : "Override Wall Loops", "Default" : false }
        definition.overrideWallLoops is boolean;
        if (definition.overrideWallLoops)
        {
            annotation { "Name" : "Wall Loops" }
            isInteger(definition.wallLoops, { (unitless) : [1, 4, 20] } as IntegerBoundSpec);
        }

        // 2. Sparse Infill Density
        annotation { "Name" : "Override Infill Density", "Default" : false }
        definition.overrideInfillDensity is boolean;
        if (definition.overrideInfillDensity)
        {
            annotation { "Name" : "Infill Density (%)" }
            isInteger(definition.infillDensityPct, { (unitless) : [0, 25, 100] } as IntegerBoundSpec);
        }

        // 3. Enable Support
        annotation { "Name" : "Override Auto Support", "Default" : false }
        definition.overrideEnableSupport is boolean;
        if (definition.overrideEnableSupport)
        {
            annotation { "Name" : "Enable Support", "Default" : false }
            definition.enableSupport is boolean;
        }

        // 4. Support Type (Object-level in OrcaSlicer)
        annotation { "Name" : "Override Support Type", "Default" : false }
        definition.overrideSupportType is boolean;
        if (definition.overrideSupportType)
        {
            annotation { "Name" : "Support Type", "Default" : OrcaSupportType.TREE_MANUAL }
            definition.supportType is OrcaSupportType;
        }

        // 5. Bridge Counterbore Holes (Object-level in OrcaSlicer)
        annotation { "Name" : "Override Bridge Counterbore Holes", "Default" : false }
        definition.overrideCounterboreBridging is boolean;
        if (definition.overrideCounterboreBridging)
        {
            annotation { "Name" : "Bridge Counterbore Holes", "Default" : OrcaCounterboreBridging.PARTIALLY_BRIDGED }
            definition.counterboreBridging is OrcaCounterboreBridging;
        }

        // 6. Freeform escape hatch for any other Orca model_settings.config key=value overrides
        // Example: fuzzy_skin=outside, ironing_type=top, support_style=tree_organic
        annotation { "Name" : "Extra Overrides (key=value, ...)", "Default" : "" }
        definition.extraOverrides is string;
    }
    {
        var isFaceMode = (definition.targetMode == OrcaTargetMode.FACES_AS_SHELL);
        var subtypeStr = isFaceMode
            ? FACE_ROLE_MAP[definition.faceRole]
            : SUBTYPE_MAP[definition.subtype];

        var targetBodies = definition.parts;

        if (isFaceMode)
        {
            var halfT = definition.shellThickness / 2;
            opThicken(context, id + "faceShell", {
                "entities" : definition.faces,
                "thickness1" : halfT,
                "thickness2" : halfT
            });
            targetBodies = qCreatedBy(id + "faceShell", EntityType.BODY);
        }

        var configMap = {
            "subtype" : subtypeStr
        };

        if (definition.overrideWallLoops)
        {
            configMap["wall_loops"] = toString(definition.wallLoops);
        }
        if (definition.overrideInfillDensity)
        {
            configMap["sparse_infill_density"] = toString(definition.infillDensityPct) ~ "%";
        }
        if (definition.overrideEnableSupport)
        {
            configMap["enable_support"] = definition.enableSupport ? "1" : "0";
        }
        if (definition.overrideSupportType)
        {
            configMap["support_type"] = SUPPORT_TYPE_MAP[definition.supportType];
        }
        if (definition.overrideCounterboreBridging)
        {
            configMap["counterbore_hole_bridging"] = COUNTERBORE_BRIDGING_MAP[definition.counterboreBridging];
        }
        if (definition.extraOverrides is string && definition.extraOverrides != "")
        {
            configMap["extra_overrides"] = definition.extraOverrides;
        }

        setAttribute(context, {
            "entities" : targetBodies,
            "name" : "orca_config",
            "attribute" : configMap
        });

        // Visual cue in Print_Prep so modifier/blocker/enforcer/negative volumes stay translucent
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
    });
