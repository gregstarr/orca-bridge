FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * OrcaPartConfig (Hybrid MVP)
 * Attaches non-destructive per-body Orca Slicer metadata ("orca_config") to solid bodies
 * in an Onshape Print_Prep Part Studio. Keeps quick toggles for the 3 most common settings
 * (Wall Loops, Infill %, Auto Support) plus a freeform Extra Overrides (key=value, ...)
 * text field that passes any Orca model_settings.config key straight through.
 */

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

const SUBTYPE_MAP = {
    (OrcaPartSubtype.NORMAL_PART) : "normal_part",
    (OrcaPartSubtype.MODIFIER_PART) : "modifier_part",
    (OrcaPartSubtype.NEGATIVE_PART) : "negative_part",
    (OrcaPartSubtype.SUPPORT_BLOCKER) : "support_blocker",
    (OrcaPartSubtype.SUPPORT_ENFORCER) : "support_enforcer"
};

annotation { "Feature Type Name" : "Orca Part Config" }
export const orcaPartConfig = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Target solid bodies", "Filter" : EntityType.BODY && BodyType.SOLID }
        definition.parts is Query;

        annotation { "Name" : "Part Role (subtype)", "Default" : OrcaPartSubtype.NORMAL_PART }
        definition.subtype is OrcaPartSubtype;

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

        // 4. Freeform escape hatch for any other Orca model_settings.config key=value overrides
        // Example: sparse_infill_pattern=rectilinear, ironing_type=top, top_shell_layers=5
        annotation { "Name" : "Extra Overrides (key=value, ...)", "Default" : "" }
        definition.extraOverrides is string;
    }
    {
        var configMap = {
            "subtype" : SUBTYPE_MAP[definition.subtype]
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
        if (definition.extraOverrides is string && definition.extraOverrides != "")
        {
            configMap["extra_overrides"] = definition.extraOverrides;
        }

        setAttribute(context, {
            "entities" : definition.parts,
            "name" : "orca_config",
            "attribute" : configMap
        });

        // Visual cue in Print_Prep so modifier/blocker/enforcer/negative volumes stay translucent
        if (definition.subtype == OrcaPartSubtype.MODIFIER_PART)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.95, 0.55, 0.12, 0.35)
            });
        }
        else if (definition.subtype == OrcaPartSubtype.SUPPORT_BLOCKER)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.86, 0.22, 0.22, 0.30)
            });
        }
        else if (definition.subtype == OrcaPartSubtype.SUPPORT_ENFORCER)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.16, 0.72, 0.42, 0.30)
            });
        }
        else if (definition.subtype == OrcaPartSubtype.NEGATIVE_PART)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.45, 0.45, 0.55, 0.30)
            });
        }
    });
