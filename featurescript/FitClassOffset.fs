FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * FitClassOffset (Layer 1 Printer-Calibrated Fit Classes)
 * Applies named FDM clearance presets (Press, Snug, Slide, Print-in-Place, Interference,
 * or Custom) directly to mating faces via opOffsetFace, with an optional global printer
 * bias (driveable from a Variable Studio variable like #fit_bias) so switching filaments
 * or printers updates every clearance cleanly.
 */

export enum FdmFitClass
{
    annotation { "Name" : "Interference (-0.05 mm tight)" }
    INTERFERENCE,
    annotation { "Name" : "Press Fit (0.05 mm clearance)" }
    PRESS,
    annotation { "Name" : "Snug Hand Fit (0.12 mm clearance)" }
    SNUG,
    annotation { "Name" : "Slide Fit (0.20 mm clearance)" }
    SLIDE,
    annotation { "Name" : "Loose / Print-in-Place (0.35 mm clearance)" }
    LOOSE_PIP,
    annotation { "Name" : "Custom" }
    CUSTOM
}

export enum FitDirection
{
    annotation { "Name" : "Add Clearance (shrink solid / enlarge hole)" }
    ADD_CLEARANCE,
    annotation { "Name" : "Add Material (grow solid / tighten hole)" }
    ADD_MATERIAL
}

const FIT_CLEARANCE_BOUNDS = {
    (millimeter) : [-2.0, 0.20, 5.0]
} as LengthBoundSpec;

const FIT_BIAS_BOUNDS = {
    (millimeter) : [-1.0, 0.0, 1.0]
} as LengthBoundSpec;

annotation { "Feature Type Name" : "Fit Class Offset" }
export const fitClassOffset = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Mating faces", "Filter" : EntityType.FACE }
        definition.faces is Query;

        annotation { "Name" : "Fit class", "Default" : FdmFitClass.SLIDE }
        definition.fitClass is FdmFitClass;

        if (definition.fitClass == FdmFitClass.CUSTOM)
        {
            annotation { "Name" : "Custom clearance" }
            isLength(definition.customClearance, FIT_CLEARANCE_BOUNDS);
        }

        annotation { "Name" : "Direction", "Default" : FitDirection.ADD_CLEARANCE }
        definition.direction is FitDirection;

        annotation { "Name" : "Printer / filament bias (optional)" }
        isLength(definition.printerBias, FIT_BIAS_BOUNDS);
    }
    {
        var baseClearance = 0.20 * millimeter;
        if (definition.fitClass == FdmFitClass.INTERFERENCE)
        {
            baseClearance = -0.05 * millimeter;
        }
        else if (definition.fitClass == FdmFitClass.PRESS)
        {
            baseClearance = 0.05 * millimeter;
        }
        else if (definition.fitClass == FdmFitClass.SNUG)
        {
            baseClearance = 0.12 * millimeter;
        }
        else if (definition.fitClass == FdmFitClass.SLIDE)
        {
            baseClearance = 0.20 * millimeter;
        }
        else if (definition.fitClass == FdmFitClass.LOOSE_PIP)
        {
            baseClearance = 0.35 * millimeter;
        }
        else
        {
            baseClearance = definition.customClearance;
        }

        var totalClearance = baseClearance + definition.printerBias;
        // In Onshape opOffsetFace, negative distance pushes faces inward (adds clearance)
        var offsetDist = (definition.direction == FitDirection.ADD_CLEARANCE)
            ? -totalClearance
            : totalClearance;

        if (abs(offsetDist) > 1e-6 * millimeter)
        {
            opOffsetFace(context, id + "offsetFit", {
                "moveFaces" : definition.faces,
                "offsetDistance" : offsetDist
            });
        }

        var mmVal = roundToPrecision(totalClearance / millimeter, 3);
        reportFeatureInfo(context, id, "Applied fit offset: " ~ mmVal ~ " mm");
    });
