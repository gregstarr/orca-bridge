FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * ModeledSupport (Layer 1 Breakaway Support Helper)
 * Select overhang faces to automatically generate breakaway support pillars or spaced
 * breakaway fins down to Z = 0 (or cleanly trimmed above lower part features) with an
 * exact top/bottom Z air gap, XY wall margin, optional stability base pad, and automatic
 * OrcaBridge metadata tagging (1 wall, 10% infill, auto-supports off).
 */

export enum ModeledSupportStyle
{
    annotation { "Name" : "Breakaway Fins (Easy Snap-Off)" }
    BREAKAWAY_FINS,
    annotation { "Name" : "Solid Pillar" }
    SOLID_PILLAR
}

export enum FinDirection
{
    annotation { "Name" : "Fins Along X" }
    ALONG_X,
    annotation { "Name" : "Fins Along Y" }
    ALONG_Y
}

const AIR_GAP_BOUNDS = {
    (millimeter) : [0.0, 0.20, 2.0]
} as LengthBoundSpec;

const XY_INSET_BOUNDS = {
    (millimeter) : [0.0, 0.40, 10.0]
} as LengthBoundSpec;

const FIN_THICK_BOUNDS = {
    (millimeter) : [0.40, 0.85, 5.0]
} as LengthBoundSpec;

const FIN_SPACE_BOUNDS = {
    (millimeter) : [1.5, 5.0, 40.0]
} as LengthBoundSpec;

const BASE_Z_BOUNDS = {
    (millimeter) : [-100.0, 0.0, 200.0]
} as LengthBoundSpec;

annotation { "Feature Type Name" : "Modeled Support" }
export const modeledSupport = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Overhang faces to support", "Filter" : EntityType.FACE }
        definition.overhangFaces is Query;

        annotation { "Name" : "Support style", "Default" : ModeledSupportStyle.BREAKAWAY_FINS, "UIHint" : UIHint.HORIZONTAL_ENUM }
        definition.style is ModeledSupportStyle;

        annotation { "Name" : "Top/bottom air gap (Z)" }
        isLength(definition.airGapZ, AIR_GAP_BOUNDS);

        annotation { "Name" : "XY edge inset (margin)" }
        isLength(definition.xyInset, XY_INSET_BOUNDS);

        if (definition.style == ModeledSupportStyle.BREAKAWAY_FINS)
        {
            annotation { "Name" : "Fin direction", "Default" : FinDirection.ALONG_X, "UIHint" : UIHint.HORIZONTAL_ENUM }
            definition.finDirection is FinDirection;

            annotation { "Name" : "Fin thickness (2x line width)" }
            isLength(definition.finThickness, FIN_THICK_BOUNDS);

            annotation { "Name" : "Fin spacing" }
            isLength(definition.finSpacing, FIN_SPACE_BOUNDS);

            annotation { "Name" : "Add 0.6 mm tie base pad", "Default" : true }
            definition.addBasePad is boolean;
        }

        annotation { "Name" : "Build plate Z height" }
        isLength(definition.baseZ, BASE_Z_BOUNDS);

        annotation { "Name" : "Trim around part body (avoid fusing)", "Default" : true }
        definition.trimAgainstPart is boolean;
        if (definition.trimAgainstPart)
        {
            annotation { "Name" : "Part bodies to clear", "Filter" : EntityType.BODY && BodyType.SOLID }
            definition.partBodies is Query;
        }

        annotation { "Name" : "Auto-tag Orca config (1 wall, 10% infill, no auto-support)", "Default" : true }
        definition.autoTagOrca is boolean;
    }
    {
        var faces = evaluateQuery(context, definition.overhangFaces);
        var createdIds = [];

        for (var fIdx = 0; fIdx < size(faces); fIdx += 1)
        {
            var face = faces[fIdx];
            var bb = evBox3d(context, { "topology" : face, "tight" : true });

            var zBot = definition.baseZ;
            var zTop = bb.minCorner[2] - definition.airGapZ;
            if (zTop <= zBot + 0.25 * millimeter)
            {
                continue;
            }

            var x0 = bb.minCorner[0] + definition.xyInset;
            var x1 = bb.maxCorner[0] - definition.xyInset;
            var y0 = bb.minCorner[1] + definition.xyInset;
            var y1 = bb.maxCorner[1] - definition.xyInset;

            var minSpan = 0.85 * millimeter;
            if (x1 - x0 < minSpan)
            {
                var cx = (bb.minCorner[0] + bb.maxCorner[0]) / 2;
                x0 = cx - minSpan / 2;
                x1 = cx + minSpan / 2;
            }
            if (y1 - y0 < minSpan)
            {
                var cy = (bb.minCorner[1] + bb.maxCorner[1]) / 2;
                y0 = cy - minSpan / 2;
                y1 = cy + minSpan / 2;
            }

            if (definition.style == ModeledSupportStyle.SOLID_PILLAR)
            {
                var pid = id + ("pillar" ~ fIdx);
                fCuboid(context, pid, {
                    "corner1" : vector(x0, y0, zBot),
                    "corner2" : vector(x1, y1, zTop)
                });
                createdIds = append(createdIds, qCreatedBy(pid, EntityType.BODY));
            }
            else
            {
                var finBodies = [];
                var ft = definition.finThickness;
                var fs = definition.finSpacing;

                if (definition.finDirection == FinDirection.ALONG_X)
                {
                    var spanY = y1 - y0;
                    var count = max(1, floor(spanY / fs) + 1);
                    if (count > 40)
                    {
                        count = 40;
                    }
                    var stepY = (count > 1) ? (spanY - ft) / (count - 1) : 0 * millimeter;
                    for (var k = 0; k < count; k += 1)
                    {
                        var fy0 = (count > 1) ? (y0 + k * stepY) : ((y0 + y1 - ft) / 2);
                        var fid = id + ("finX_" ~ fIdx ~ "_" ~ k);
                        fCuboid(context, fid, {
                            "corner1" : vector(x0, fy0, zBot),
                            "corner2" : vector(x1, fy0 + ft, zTop)
                        });
                        finBodies = append(finBodies, qCreatedBy(fid, EntityType.BODY));
                    }
                }
                else
                {
                    var spanX = x1 - x0;
                    var count = max(1, floor(spanX / fs) + 1);
                    if (count > 40)
                    {
                        count = 40;
                    }
                    var stepX = (count > 1) ? (spanX - ft) / (count - 1) : 0 * millimeter;
                    for (var k = 0; k < count; k += 1)
                    {
                        var fx0 = (count > 1) ? (x0 + k * stepX) : ((x0 + x1 - ft) / 2);
                        var fid = id + ("finY_" ~ fIdx ~ "_" ~ k);
                        fCuboid(context, fid, {
                            "corner1" : vector(fx0, y0, zBot),
                            "corner2" : vector(fx0 + ft, y1, zTop)
                        });
                        finBodies = append(finBodies, qCreatedBy(fid, EntityType.BODY));
                    }
                }

                if (definition.addBasePad && zTop > zBot + 1.0 * millimeter)
                {
                    var padId = id + ("pad" ~ fIdx);
                    fCuboid(context, padId, {
                        "corner1" : vector(x0, y0, zBot),
                        "corner2" : vector(x1, y1, zBot + 0.6 * millimeter)
                    });
                    finBodies = append(finBodies, qCreatedBy(padId, EntityType.BODY));
                }

                var groupQuery = qUnion(finBodies);
                if (size(finBodies) > 1 && definition.addBasePad)
                {
                    try silent
                    {
                        opBoolean(context, id + ("unionFins" ~ fIdx), {
                            "tools" : groupQuery,
                            "operationType" : BooleanOperationType.UNION
                        });
                    }
                }
                createdIds = append(createdIds, groupQuery);
            }
        }

        if (size(createdIds) == 0)
        {
            reportFeatureInfo(context, id, "No support generated (overhang too close to build plate Z).");
            return;
        }

        var allSupports = qUnion(createdIds);

        // Trim supports against lower part geometry + bottom air gap so they never fuse into the part
        if (definition.trimAgainstPart && !isQueryEmpty(context, definition.partBodies))
        {
            try silent
            {
                opBoolean(context, id + "trimDirect", {
                    "targets" : allSupports,
                    "tools" : definition.partBodies,
                    "operationType" : BooleanOperationType.SUBTRACTION,
                    "keepTools" : true
                });
            }

            if (definition.airGapZ > 0 * millimeter)
            {
                try silent
                {
                    opPattern(context, id + "gapToolCopy", {
                        "entities" : definition.partBodies,
                        "transforms" : [transform(vector(0 * millimeter, 0 * millimeter, definition.airGapZ))],
                        "instanceNames" : ["gap_copy"]
                    });
                    opBoolean(context, id + "trimBottomGap", {
                        "targets" : allSupports,
                        "tools" : qCreatedBy(id + "gapToolCopy", EntityType.BODY),
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });
                }
            }
        }

        // Style and auto-tag support bodies for OrcaBridge
        var finalSupports = qBodyType(allSupports, BodyType.SOLID);
        if (definition.autoTagOrca)
        {
            setAttribute(context, {
                "entities" : finalSupports,
                "name" : "orca_config",
                "attribute" : {
                    "subtype" : "normal_part",
                    "wall_loops" : "1",
                    "sparse_infill_density" : "10%",
                    "enable_support" : "0"
                }
            });
        }

        setProperty(context, {
            "entities" : finalSupports,
            "propertyType" : PropertyType.APPEARANCE,
            "value" : color(0.12, 0.72, 0.72, 0.42)
        });
    });
