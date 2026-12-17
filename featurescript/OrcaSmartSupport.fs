FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * OrcaSmartSupport (Hybrid CAD + Orca Slicer Smart Drum Custom Support)
 *
 * Core Architectural Pattern ("Smart Drum"):
 *  - FeatureScript owns geometric precision:
 *      * Bed coordinate frame + deterministic mid-plane Z-quantization (with firstLayerHeight)
 *      * Extrude-first, edge-aware opOffsetFace (inset from vertical walls, flush/extended on free edges)
 *      * Lower-body obstruction trimming with bottomZGapLayers and floating-island cleanup
 *      * Configurable slatted top contact rails perpendicular to overhang bridge span
 *      * 2-layer base flange (OUTWARD/INWARD/BOTH), vertical collapse C-slit,
 *        optional multi-material split interface cap, and conformal support_blocker
 *      * Automatic orca_config attribute tagging + deterministic naming + viewport diagnostics
 *  - Orca Slicer owns internal hollowing & roof leveling via orca_config:
 *      * wall_loops = 1, bottom_shell_layers = 0, top_shell_layers = solidCapLayers,
 *        sparse_infill_pattern = "lightning" (15%), enable_support = "0"
 */

export enum FlangeDirection
{
    annotation { "Name" : "Outward" }
    OUTWARD,
    annotation { "Name" : "Inward" }
    INWARD,
    annotation { "Name" : "Both" }
    BOTH
}

const LAYER_H_BOUNDS = {
    (millimeter) : [0.04, 0.20, 0.60]
} as LengthBoundSpec;

const FIRST_LAYER_H_BOUNDS = {
    (millimeter) : [0.08, 0.20, 0.60]
} as LengthBoundSpec;

const LINE_W_BOUNDS = {
    (millimeter) : [0.20, 0.42, 1.20]
} as LengthBoundSpec;

const XY_CLEARANCE_BOUNDS = {
    (millimeter) : [0.0, 0.50, 5.0]
} as LengthBoundSpec;

const FREE_EDGE_BOUNDS = {
    (millimeter) : [-1.0, 0.20, 3.0]
} as LengthBoundSpec;

const RAIL_W_BOUNDS = {
    (millimeter) : [0.25, 0.50, 4.0]
} as LengthBoundSpec;

const RAIL_PITCH_BOUNDS = {
    (millimeter) : [0.60, 1.80, 10.0]
} as LengthBoundSpec;

const RAIL_LAYERS_BOUNDS = {
    (unitless) : [1, 1, 5]
} as IntegerBoundSpec;

const RAIL_ANGLE_BOUNDS = {
    (degree) : [-180, 0, 180]
} as AngleBoundSpec;

const FLANGE_W_BOUNDS = {
    (millimeter) : [0.8, 3.0, 20.0]
} as LengthBoundSpec;

const SLIT_W_BOUNDS = {
    (millimeter) : [0.40, 0.90, 5.0]
} as LengthBoundSpec;

const GAP_LAYERS_BOUNDS = {
    (unitless) : [0, 1, 5]
} as IntegerBoundSpec;

const CAP_LAYERS_BOUNDS = {
    (unitless) : [2, 3, 6]
} as IntegerBoundSpec;

const WALL_LOOPS_BOUNDS = {
    (unitless) : [1, 1, 4]
} as IntegerBoundSpec;

const INFILL_PCT_BOUNDS = {
    (unitless) : [0, 15, 50]
} as IntegerBoundSpec;

const EXTRUDER_BOUNDS = {
    (unitless) : [1, 2, 16]
} as IntegerBoundSpec;

annotation { "Feature Type Name" : "Orca Smart Support" }
export const orcaSmartSupport = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Overhang faces (horizontal -Z)", "Filter" : EntityType.FACE }
        definition.overhangFaces is Query;

        annotation { "Name" : "XY clearance from vertical walls" }
        isLength(definition.xyClearance, XY_CLEARANCE_BOUNDS);

        annotation { "Name" : "Top Z gap (layers)" }
        isInteger(definition.topZGapLayers, GAP_LAYERS_BOUNDS);

        annotation { "Name" : "Bottom Z gap above obstructions (layers)" }
        isInteger(definition.bottomZGapLayers, GAP_LAYERS_BOUNDS);

        annotation { "Name" : "Free outer edge offset" }
        isLength(definition.freeEdgeOffset, FREE_EDGE_BOUNDS);

        annotation { "Name" : "Auto-merge coplanar faces", "Default" : true }
        definition.autoMergeCoplanar is boolean;

        // ----- Smart Drum Options -----
        annotation { "Name" : "Solid cap layers (top_shell_layers)" }
        isInteger(definition.solidCapLayers, CAP_LAYERS_BOUNDS);

        annotation { "Name" : "Enable slatted top contact rails", "Default" : true }
        definition.enableSlattedTop is boolean;
        if (definition.enableSlattedTop)
        {
            annotation { "Name" : "Rail height (layers)" }
            isInteger(definition.railLayers, RAIL_LAYERS_BOUNDS);

            annotation { "Name" : "Rail width" }
            isLength(definition.railWidth, RAIL_W_BOUNDS);

            annotation { "Name" : "Rail center-to-center pitch" }
            isLength(definition.railPitch, RAIL_PITCH_BOUNDS);

            annotation { "Name" : "Rail reference edge (rails run perpendicular)", "Filter" : EntityType.EDGE, "MaxNumberOfPicks" : 1 }
            definition.railDirectionEdge is Query;

            annotation { "Name" : "Fallback rail angle" }
            isAngle(definition.railAngle, RAIL_ANGLE_BOUNDS);
        }

        annotation { "Name" : "Enable 2-layer base flange", "Default" : true }
        definition.enableBaseFlange is boolean;
        if (definition.enableBaseFlange)
        {
            annotation { "Name" : "Base flange direction", "Default" : FlangeDirection.OUTWARD }
            definition.flangeDirection is FlangeDirection;

            annotation { "Name" : "Base flange width" }
            isLength(definition.flangeWidth, FLANGE_W_BOUNDS);
        }

        annotation { "Name" : "Enable vertical collapse C-slit", "Default" : false }
        definition.enableCollapseSlit is boolean;
        if (definition.enableCollapseSlit)
        {
            annotation { "Name" : "C-slit width" }
            isLength(definition.slitWidth, SLIT_W_BOUNDS);

            annotation { "Name" : "Optional slit location (vertex or mate connector)", "Filter" : EntityType.VERTEX || BodyType.MATE_CONNECTOR, "MaxNumberOfPicks" : 1 }
            definition.slitLocation is Query;
        }

        annotation { "Name" : "Split multi-material interface cap (0-gap)", "Default" : false }
        definition.splitInterfaceCap is boolean;
        if (definition.splitInterfaceCap)
        {
            annotation { "Name" : "Interface cap extruder slot" }
            isInteger(definition.interfaceExtruder, EXTRUDER_BOUNDS);
        }

        // ----- Orca Slicer Bridge Settings -----
        annotation { "Name" : "Wall loops" }
        isInteger(definition.wallLoops, WALL_LOOPS_BOUNDS);

        annotation { "Name" : "Lightning infill density (%)" }
        isInteger(definition.infillDensity, INFILL_PCT_BOUNDS);

        annotation { "Name" : "Generate companion support_blocker", "Default" : false }
        definition.generateSupportBlocker is boolean;

        // ----- Foldable Shared Build Plate & Slicer Grid Settings -----
        annotation { "Group Name" : "Build plate & slicer grid", "Collapsed By Default" : true }
        {
            annotation { "Name" : "Use custom build-plate frame", "Default" : false }
            definition.useCustomBedFrame is boolean;
            if (definition.useCustomBedFrame)
            {
                annotation { "Name" : "Build-plate mate connector", "Filter" : BodyType.MATE_CONNECTOR, "MaxNumberOfPicks" : 1 }
                definition.bedConnector is Query;
            }

            annotation { "Name" : "Layer height" }
            isLength(definition.layerHeight, LAYER_H_BOUNDS);

            annotation { "Name" : "First layer height" }
            isLength(definition.firstLayerHeight, FIRST_LAYER_H_BOUNDS);

            annotation { "Name" : "Line width" }
            isLength(definition.lineWidth, LINE_W_BOUNDS);
        }
    }
    {
        var bedCS = WORLD_COORD_SYSTEM;
        if (definition.useCustomBedFrame)
        {
            if (isQueryEmpty(context, definition.bedConnector))
            {
                throw regenError("Select a build-plate mate connector or disable 'Use custom build-plate frame'.", ["bedConnector"]);
            }
            bedCS = evMateConnector(context, { "mateConnector" : definition.bedConnector });
        }

        // Snapshot non-support solid bodies + cache their bedCS bboxes once BEFORE creating any new geometry
        var nonSupportEntries = collectNonSupportEntries(context, bedCS);

        buildSmartDrum(context, id, definition, bedCS, nonSupportEntries);
    });


// =============================================================================
// SHARED GEOMETRY & LAYER-GRID HELPERS
// =============================================================================

function collectNonSupportEntries(context is Context, bedCS is CoordSystem) returns array
{
    var allSolidsQ = qAllModifiableSolidBodies();
    var nonSupportQ = qSubtraction(allSolidsQ, qHasAttribute(allSolidsQ, "orca_support_role"));
    var bodies = evaluateQuery(context, nonSupportQ);
    var out = [];
    for (var b in bodies)
    {
        out = append(out, {
            "body" : b,
            "bounds" : evBox3d(context, { "topology" : b, "tight" : true, "cSys" : bedCS })
        });
    }
    return out;
}

function build8WayXYOffsets(bedCS is CoordSystem, dist is ValueWithUnits) returns array
{
    var xV = bedCS.xAxis;
    var yV = yAxis(bedCS);
    var dDiag = dist * 0.70710678;
    return [
        xV * dist,
        -xV * dist,
        yV * dist,
        -yV * dist,
        (xV + yV) * dDiag,
        (xV - yV) * dDiag,
        (-xV + yV) * dDiag,
        (-xV - yV) * dDiag
    ];
}

function xyBboxGap(bbA is Box3d, bbB is Box3d) returns ValueWithUnits
{
    var dx = max(0 * millimeter, max(bbA.minCorner[0] - bbB.maxCorner[0], bbB.minCorner[0] - bbA.maxCorner[0]));
    var dy = max(0 * millimeter, max(bbA.minCorner[1] - bbB.maxCorner[1], bbB.minCorner[1] - bbA.maxCorner[1]));
    return norm(vector(dx, dy));
}

function pointZInCS(pt is Vector, cs is CoordSystem) returns ValueWithUnits
{
    return dot(pt - cs.origin, cs.zAxis);
}

/**
 * Exact top Z boundary of printed layer `layerNum` (1-indexed), accounting for firstLayerHeight.
 * Layer 1: [0, flh], mid = 0.5 * flh
 * Layer n (n >= 2): [flh + (n - 2)*lh, flh + (n - 1)*lh], mid = flh + (n - 1.5)*lh
 */
function layerTopZ(layerNum is number, flh is ValueWithUnits, lh is ValueWithUnits) returns ValueWithUnits
{
    if (layerNum <= 0)
    {
        return 0 * millimeter;
    }
    if (layerNum == 1)
    {
        return flh;
    }
    return flh + (layerNum - 1) * lh;
}

/**
 * First 1-indexed printed layer whose mid-plane is >= zVal (i.e. first layer slicing an overhang at zVal).
 */
function firstSlicedLayerAbove(zVal is ValueWithUnits, flh is ValueWithUnits, lh is ValueWithUnits) returns number
{
    if (zVal <= 0.5 * flh + 1e-6 * millimeter)
    {
        return 1;
    }
    var n = ceil((zVal - flh) / lh + 1.5 - 1e-6);
    if (n < 2)
    {
        n = 2;
    }
    return n;
}

/**
 * Last 1-indexed printed layer whose mid-plane is <= zVal (i.e. top sliced layer of a lower shelf at zVal).
 */
function lastSlicedLayerBelow(zVal is ValueWithUnits, flh is ValueWithUnits, lh is ValueWithUnits) returns number
{
    if (zVal < 0.5 * flh - 1e-6 * millimeter)
    {
        return 0;
    }
    if (zVal < flh + 0.5 * lh - 1e-6 * millimeter)
    {
        return 1;
    }
    var n = floor((zVal - flh) / lh + 1.5 + 1e-6);
    if (n < 1)
    {
        n = 1;
    }
    return n;
}

function cross2D(a is Vector, b is Vector, c is Vector) returns number
{
    var ax = a[0] / millimeter;
    var ay = a[1] / millimeter;
    var bx = b[0] / millimeter;
    var by = b[1] / millimeter;
    var cx = c[0] / millimeter;
    var cy = c[1] / millimeter;
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
}

/**
 * 2D Convex Hull (Andrew's monotone chain) returning an ordered counter-clockwise array of 2D Vectors.
 */
function convexHull2D(rawPts is array) returns array
{
    if (size(rawPts) < 3)
    {
        return rawPts;
    }

    // Pre-deduplicate near-identical points in O(N) on a 0.01 mm grid before exact strict weak sort
    var seen = {};
    var deduped = [];
    var gridStep = 0.01 * millimeter;
    for (var p in rawPts)
    {
        var key = toString(round(p[0] / gridStep)) ~ "_" ~ toString(round(p[1] / gridStep));
        if (seen[key] == undefined)
        {
            seen[key] = true;
            deduped = append(deduped, p);
        }
    }
    if (size(deduped) < 3)
    {
        return deduped;
    }

    // Strict weak ordering (exact lexicographical X then Y)
    var pts = sort(deduped, function(a, b)
    {
        if (a[0] < b[0])
        {
            return -1;
        }
        if (a[0] > b[0])
        {
            return 1;
        }
        if (a[1] < b[1])
        {
            return -1;
        }
        if (a[1] > b[1])
        {
            return 1;
        }
        return 0;
    });

    // Final exact adjacency dedup guard
    var uniq = [pts[0]];
    for (var i = 1; i < size(pts); i += 1)
    {
        if (norm(pts[i] - uniq[size(uniq) - 1]) > 0.01 * millimeter)
        {
            uniq = append(uniq, pts[i]);
        }
    }
    if (size(uniq) < 3)
    {
        return uniq;
    }

    var lower = [];
    for (var p in uniq)
    {
        while (size(lower) >= 2 && cross2D(lower[size(lower) - 2], lower[size(lower) - 1], p) <= 1e-5)
        {
            lower = resize(lower, size(lower) - 1);
        }
        lower = append(lower, p);
    }

    var upper = [];
    for (var i = size(uniq) - 1; i >= 0; i -= 1)
    {
        var p = uniq[i];
        while (size(upper) >= 2 && cross2D(upper[size(upper) - 2], upper[size(upper) - 1], p) <= 1e-5)
        {
            upper = resize(upper, size(upper) - 1);
        }
        upper = append(upper, p);
    }

    var hull = [];
    for (var i = 0; i < size(lower) - 1; i += 1)
    {
        hull = append(hull, lower[i]);
    }
    for (var i = 0; i < size(upper) - 1; i += 1)
    {
        hull = append(hull, upper[i]);
    }
    return hull;
}

/**
 * Bridge non-touching coplanar overhang faces into one unified drum footprint via 2D convex hull.
 */
function buildCoplanarHullBridge(context is Context, id is Id, faces is array, bedCS is CoordSystem, zOver is ValueWithUnits) returns Query
{
    var overPlane = plane(bedCS.origin + bedCS.zAxis * zOver, bedCS.zAxis, bedCS.xAxis);
    var pts2d = [];

    for (var f in faces)
    {
        var edges = evaluateQuery(context, qAdjacent(f, AdjacencyType.EDGE, EntityType.EDGE));
        for (var e in edges)
        {
            var isStraight = false;
            try silent
            {
                var cDef = evCurveDefinition(context, { "edge" : e });
                if (cDef is Line)
                {
                    isStraight = true;
                }
            }
            var steps = isStraight ? 1 : 16;
            for (var s = 0; s <= steps; s += 1)
            {
                try silent
                {
                    var p3 = evEdgeTangentLine(context, {
                        "edge" : e,
                        "parameter" : s / steps
                    }).origin;
                    pts2d = append(pts2d, worldToPlane(overPlane, p3));
                }
            }
        }
    }

    var hull = convexHull2D(pts2d);
    if (size(hull) < 3)
    {
        return qNothing();
    }

    var closedHull = append(hull, hull[0]);
    var skId = id + "hullSk";
    var sk = newSketchOnPlane(context, skId, {
        "sketchPlane" : overPlane
    });
    skPolyline(sk, "hullPoly", { "points" : closedHull });
    skSolve(sk);

    var extId = id + "hullExt";
    opExtrude(context, extId, {
        "entities" : qSketchRegion(skId),
        "direction" : -bedCS.zAxis,
        "endBound" : BoundingType.BLIND,
        "endDepth" : zOver
    });
    opDeleteBodies(context, id + "hullSkDel", {
        "entities" : qCreatedBy(skId, EntityType.BODY)
    });
    return qCreatedBy(extId, EntityType.BODY);
}

/**
 * Guaranteed 2D beveled convex-hull outward pad fallback for curved/concave footprints where opOffsetFace fails.
 */
function buildExpandedFootprintPad(context is Context, id is Id, botFaces is array, bedCS is CoordSystem, zBase is ValueWithUnits, expandDist is ValueWithUnits, padH is ValueWithUnits) returns Query
{
    var bedPlane = plane(bedCS.origin + bedCS.zAxis * zBase, bedCS.zAxis, bedCS.xAxis);
    var created = [];

    for (var fIdx = 0; fIdx < size(botFaces); fIdx += 1)
    {
        var pts2d = [];
        var edges = evaluateQuery(context, qAdjacent(botFaces[fIdx], AdjacencyType.EDGE, EntityType.EDGE));
        for (var e in edges)
        {
            var isStraight = false;
            try silent
            {
                var cDef = evCurveDefinition(context, { "edge" : e });
                if (cDef is Line)
                {
                    isStraight = true;
                }
            }
            var steps = isStraight ? 1 : 12;
            for (var s = 0; s <= steps; s += 1)
            {
                try silent
                {
                    var p3 = evEdgeTangentLine(context, {
                        "edge" : e,
                        "parameter" : s / steps
                    }).origin;
                    pts2d = append(pts2d, worldToPlane(bedPlane, p3));
                }
            }
        }

        var hull = convexHull2D(pts2d);
        var n = size(hull);
        if (n < 3)
        {
            continue;
        }

        var offsetPts = [];
        for (var i = 0; i < n; i += 1)
        {
            var prev = hull[(i - 1 + n) % n];
            var cur = hull[i];
            var nxt = hull[(i + 1) % n];
            var e1 = cur - prev;
            var e2 = nxt - cur;
            if (norm(e1) < 1e-4 * millimeter || norm(e2) < 1e-4 * millimeter)
            {
                continue;
            }
            var d1 = normalize(e1);
            var d2 = normalize(e2);
            // Right-hand outward normals of CCW convex hull edges
            var n1 = vector(d1[1], -d1[0]);
            var n2 = vector(d2[1], -d2[0]);
            var p1 = cur + n1 * expandDist;
            var p2 = cur + n2 * expandDist;
            offsetPts = append(offsetPts, p1);
            if (norm(p2 - p1) > 0.05 * millimeter)
            {
                offsetPts = append(offsetPts, p2);
            }
        }

        if (size(offsetPts) < 3)
        {
            continue;
        }
        offsetPts = append(offsetPts, offsetPts[0]);

        var skId = id + ("padSk_" ~ fIdx);
        var extId = id + ("padExt_" ~ fIdx);
        try silent
        {
            var sk = newSketchOnPlane(context, skId, { "sketchPlane" : bedPlane });
            skPolyline(sk, "padPoly", { "points" : offsetPts });
            skSolve(sk);
            opExtrude(context, extId, {
                "entities" : qSketchRegion(skId),
                "direction" : bedCS.zAxis,
                "endBound" : BoundingType.BLIND,
                "endDepth" : padH
            });
            created = append(created, qCreatedBy(extId, EntityType.BODY));
        }
        if (!isQueryEmpty(context, qCreatedBy(skId, EntityType.BODY)))
        {
            try silent
            {
                opDeleteBodies(context, id + ("padSkDel_" ~ fIdx), {
                    "entities" : qCreatedBy(skId, EntityType.BODY)
                });
            }
        }
    }

    if (size(created) == 0)
    {
        return qNothing();
    }
    return qUnion(created);
}

function createBoxInCS(context is Context, id is Id, cs is CoordSystem, minPt is Vector, maxPt is Vector) returns Query
{
    var skId = id + "sk";
    var basePlane = plane(cs.origin + cs.zAxis * minPt[2], cs.zAxis, cs.xAxis);
    var sk = newSketchOnPlane(context, skId, {
        "sketchPlane" : basePlane
    });
    skRectangle(sk, "rect", {
        "firstCorner" : vector(minPt[0], minPt[1]),
        "secondCorner" : vector(maxPt[0], maxPt[1])
    });
    skSolve(sk);

    var extId = id + "ext";
    opExtrude(context, extId, {
        "entities" : qSketchRegion(skId),
        "direction" : cs.zAxis,
        "endBound" : BoundingType.BLIND,
        "endDepth" : maxPt[2] - minPt[2]
    });
    opDeleteBodies(context, id + "skDel", {
        "entities" : qCreatedBy(skId, EntityType.BODY)
    });
    return qCreatedBy(extId, EntityType.BODY);
}

function tagSupportBody(context is Context, bodyQ is Query, role is string, cfg is map, displayName is string, col is Color)
{
    setAttribute(context, {
        "entities" : bodyQ,
        "name" : "orca_config",
        "attribute" : cfg
    });
    setAttribute(context, {
        "entities" : bodyQ,
        "name" : "orca_support_role",
        "attribute" : role
    });
    setProperty(context, {
        "entities" : bodyQ,
        "propertyType" : PropertyType.APPEARANCE,
        "value" : col
    });
    setProperty(context, {
        "entities" : bodyQ,
        "propertyType" : PropertyType.NAME,
        "value" : displayName
    });
}


// =============================================================================
// MODE 1: SMART DRUM (Milestones 1, 2, & Interface Cap)
// =============================================================================

function buildSmartDrum(context is Context, id is Id, definition is map, bedCS is CoordSystem, nonSupportEntries is array)
{
    var selectedFaces = evaluateQuery(context, definition.overhangFaces);
    if (size(selectedFaces) == 0)
    {
        throw regenError("Select at least one planar downward-facing overhang face.", ["overhangFaces"]);
    }

    var lh = definition.layerHeight;
    var flh = definition.firstLayerHeight;
    var lw = definition.lineWidth;

    // 1. Validate planar -Z overhang faces and record owner body + tight bedCS bbox
    var validItems = [];
    var rejectedCount = 0;
    for (var i = 0; i < size(selectedFaces); i += 1)
    {
        var f = selectedFaces[i];
        var fp = undefined;
        try silent
        {
            fp = evPlane(context, { "face" : f });
        }
        if (fp == undefined)
        {
            rejectedCount += 1;
            continue;
        }
        if (dot(fp.normal, -bedCS.zAxis) < 0.99)
        {
            rejectedCount += 1;
            continue;
        }
        var zOver = pointZInCS(fp.origin, bedCS);
        if (zOver <= flh + lh * 0.5)
        {
            reportFeatureWarning(context, id, "Skipped an overhang face that is too close to the build plate (Z <= first layer + 0.5 layer).");
            continue;
        }
        var ownerQ = qOwnerBody(f);
        var ownerBodies = evaluateQuery(context, ownerQ);
        var ownerTid = "";
        if (size(ownerBodies) > 0)
        {
            var tids = transientQueriesToStrings([ownerBodies[0]]);
            if (size(tids) > 0)
            {
                ownerTid = tids[0];
            }
        }
        validItems = append(validItems, {
            "face" : f,
            "owner" : ownerQ,
            "ownerTid" : ownerTid,
            "zOverhang" : zOver,
            "bbox" : evBox3d(context, { "topology" : f, "tight" : true, "cSys" : bedCS })
        });
    }

    if (rejectedCount > 0)
    {
        reportFeatureWarning(context, id, "Skipped " ~ toString(rejectedCount) ~ " non-horizontal or curved face(s): Smart Drum supports planar horizontal (-Z) overhangs.");
    }
    if (size(validItems) == 0)
    {
        throw regenError("No valid horizontal downward-facing (-Z) overhang faces found.", ["overhangFaces"]);
    }

    // Group coplanar overhang faces ONLY when on the same owner body AND within XY proximity threshold
    var mergeXYTol = 2 * max(definition.xyClearance, 5 * millimeter);
    var groups = [];
    if (definition.autoMergeCoplanar)
    {
        for (var item in validItems)
        {
            var matchingIdxs = [];
            for (var g = 0; g < size(groups); g += 1)
            {
                if (groups[g].parentTid != item.ownerTid)
                {
                    continue;
                }
                if (abs(groups[g].zOverhang - item.zOverhang) >= 0.01 * millimeter)
                {
                    continue;
                }
                var isNear = false;
                for (var gbb in groups[g].bboxes)
                {
                    if (xyBboxGap(item.bbox, gbb) <= mergeXYTol)
                    {
                        isNear = true;
                        break;
                    }
                }
                if (isNear)
                {
                    matchingIdxs = append(matchingIdxs, g);
                }
            }
            if (size(matchingIdxs) == 0)
            {
                groups = append(groups, {
                    "zOverhang" : item.zOverhang,
                    "parentTid" : item.ownerTid,
                    "faces" : [item.face],
                    "owners" : [item.owner],
                    "bboxes" : [item.bbox]
                });
            }
            else
            {
                var primaryG = matchingIdxs[0];
                groups[primaryG].faces = append(groups[primaryG].faces, item.face);
                groups[primaryG].owners = append(groups[primaryG].owners, item.owner);
                groups[primaryG].bboxes = append(groups[primaryG].bboxes, item.bbox);
                // If this face bridges multiple existing nearby groups on the same owner+Z, merge them
                if (size(matchingIdxs) > 1)
                {
                    var absorbed = {};
                    for (var mI = 1; mI < size(matchingIdxs); mI += 1)
                    {
                        var srcG = matchingIdxs[mI];
                        absorbed[srcG] = true;
                        for (var fAdd in groups[srcG].faces)
                        {
                            groups[primaryG].faces = append(groups[primaryG].faces, fAdd);
                        }
                        for (var oAdd in groups[srcG].owners)
                        {
                            groups[primaryG].owners = append(groups[primaryG].owners, oAdd);
                        }
                        for (var bAdd in groups[srcG].bboxes)
                        {
                            groups[primaryG].bboxes = append(groups[primaryG].bboxes, bAdd);
                        }
                    }
                    var compacted = [];
                    for (var g = 0; g < size(groups); g += 1)
                    {
                        if (absorbed[g] != true)
                        {
                            compacted = append(compacted, groups[g]);
                        }
                    }
                    groups = compacted;
                }
            }
        }
    }
    else
    {
        for (var item in validItems)
        {
            groups = append(groups, {
                "zOverhang" : item.zOverhang,
                "parentTid" : item.ownerTid,
                "faces" : [item.face],
                "owners" : [item.owner],
                "bboxes" : [item.bbox]
            });
        }
    }

    var allNonSupportBodies = [];
    for (var nse in nonSupportEntries)
    {
        allNonSupportBodies = append(allNonSupportBodies, nse.body);
    }
    var allNonSupportQ = (size(allNonSupportBodies) > 0) ? qUnion(allNonSupportBodies) : qNothing();
    var existingSupBodies = evaluateQuery(context, qHasAttribute(qAllModifiableSolidBodies(), "orca_support_role"));
    var drumCounter = 0;
    for (var eb in existingSupBodies)
    {
        var ebRoles = getAttributes(context, { "entities" : eb, "name" : "orca_support_role" });
        if (size(ebRoles) > 0 && ebRoles[size(ebRoles) - 1] == "smart_drum")
        {
            drumCounter += 1;
        }
    }

    // Precompute shared rail direction in bedCS XY if slatted top enabled
    var dirRail = cos(definition.railAngle) * bedCS.xAxis + sin(definition.railAngle) * yAxis(bedCS);
    if (definition.enableSlattedTop && !isQueryEmpty(context, definition.railDirectionEdge))
    {
        try silent
        {
            var edgeLine = evEdgeTangentLine(context, {
                "edge" : definition.railDirectionEdge,
                "parameter" : 0.5
            });
            var edgeXY = edgeLine.direction - bedCS.zAxis * dot(edgeLine.direction, bedCS.zAxis);
            if (norm(edgeXY) > 1e-4)
            {
                // Rails run PERPENDICULAR to the selected overhang bridge edge
                dirRail = normalize(cross(bedCS.zAxis, normalize(edgeXY)));
            }
        }
    }
    dirRail = normalize(dirRail);

    // Rail width / groove width / rail height diagnostics (emit once)
    if (definition.enableSlattedTop)
    {
        var grooveW = definition.railPitch - definition.railWidth;
        if (definition.railWidth < lw)
        {
            reportFeatureWarning(context, id, "Rail width is narrower than line width; Orca may skip or under-extrude the slatted top rails.");
        }
        if (grooveW < lw)
        {
            reportFeatureWarning(context, id, "Slatted groove width (railPitch - railWidth) is narrower than line width; adjacent rails may fuse together.");
        }
        if (definition.railLayers >= definition.solidCapLayers)
        {
            reportFeatureWarning(context, id, "Rail height (layers) is >= Solid cap layers; increase Solid cap layers so at least 1 continuous deck layer remains under the rails.");
        }
    }
    if (definition.enableCollapseSlit && definition.slitWidth < 1.8 * lw)
    {
        reportFeatureWarning(context, id, "C-slit width is narrower than 1.8x line width; thermal expansion may fuse the slit shut.");
    }

    // -------------------------------------------------------------------------
    // PROCESS EACH OVERHANG GROUP
    // -------------------------------------------------------------------------
    for (var g = 0; g < size(groups); g += 1)
    {
        var grp = groups[g];
        var gid = id + ("g" ~ g);
        var zOver = grp.zOverhang;

        // STEP 1: Mid-plane Z-quantization
        var nOverhang = firstSlicedLayerAbove(zOver, flh, lh);
        var effectiveGapLayers = definition.splitInterfaceCap ? 0 : definition.topZGapLayers;
        var nSupportTop = nOverhang - 1 - effectiveGapLayers;
        if (nSupportTop < 2)
        {
            reportFeatureWarning(context, id, "Overhang height leaves fewer than 2 layers for support after top Z gap; skipping group.");
            continue;
        }
        var zSupportTop = layerTopZ(nSupportTop, flh, lh);
        // Never allow 0-gap interface cap to physically intersect an off-grid overhang
        if (zSupportTop > zOver)
        {
            zSupportTop = zOver;
        }
        var gridNominal = layerTopZ(nOverhang - 1, flh, lh);
        if (abs(zOver - gridNominal) > 0.01 * millimeter)
        {
            reportFeatureInfo(context, id, "Overhang Z snapped to mid-plane layer grid (support top = " ~ toString(round(zSupportTop / (0.01 * millimeter)) / 100) ~ " mm).");
        }

        // STEP 2: Extrude-first from zOverhang down to Z = 0, union touching coplanar prisms
        var rawBodies = [];
        for (var fIdx = 0; fIdx < size(grp.faces); fIdx += 1)
        {
            var extId = gid + ("rawExt" ~ fIdx);
            opExtrude(context, extId, {
                "entities" : grp.faces[fIdx],
                "direction" : -bedCS.zAxis,
                "endBound" : BoundingType.BLIND,
                "endDepth" : zOver
            });
            rawBodies = append(rawBodies, qCreatedBy(extId, EntityType.BODY));
        }

        var prismQ = qUnion(rawBodies);
        if (size(rawBodies) > 1 && definition.autoMergeCoplanar)
        {
            try silent
            {
                opBoolean(context, gid + "mergeCoplanar", {
                    "tools" : prismQ,
                    "operationType" : BooleanOperationType.UNION
                });
            }
            // If selected coplanar faces don't touch horizontally, bridge them into one drum via 2D convex hull
            var postUnionSolids = evaluateQuery(context, qBodyType(prismQ, BodyType.SOLID));
            if (size(postUnionSolids) > 1)
            {
                var hullBody = qNothing();
                var hullMerged = false;
                try silent
                {
                    hullBody = buildCoplanarHullBridge(context, gid + "hullBridge", grp.faces, bedCS, zOver);
                    if (!isQueryEmpty(context, hullBody))
                    {
                        opBoolean(context, gid + "hullUnion", {
                            "tools" : qUnion([prismQ, hullBody]),
                            "operationType" : BooleanOperationType.UNION
                        });
                        hullMerged = true;
                    }
                }
                if (!hullMerged && !isQueryEmpty(context, hullBody))
                {
                    try silent
                    {
                        opDeleteBodies(context, gid + "hullClean", { "entities" : hullBody });
                    }
                }
            }
        }
        var activeSolids = evaluateQuery(context, qBodyType(prismQ, BodyType.SOLID));
        if (size(activeSolids) == 0)
        {
            continue;
        }

        var parentOwnersQ = qUnion(grp.owners);

        // Edge-aware lateral offset: classify every vertical side face via point-in-parent probe (reuse midpoint tangent plane)
        var wallAdjFaces = [];
        var activeFacesQ = qOwnedByBody(qUnion(activeSolids), EntityType.FACE);
        var allSideFaces = evaluateQuery(context, qSubtraction(activeFacesQ, qParallelPlanes(activeFacesQ, bedCS.zAxis)));
        var extraUVSamples = [
            vector(0.25, 0.5),
            vector(0.75, 0.5),
            vector(0.50, 0.25),
            vector(0.50, 0.75)
        ];

        for (var sf in allSideFaces)
        {
            var sfp = evFaceTangentPlane(context, { "face" : sf, "parameter" : vector(0.5, 0.5) });
            if (abs(dot(sfp.normal, bedCS.zAxis)) > 0.1)
            {
                continue;
            }
            var samplePlanes = [sfp];
            var isWallAdj = false;
            for (var sIdx = 0; sIdx <= size(extraUVSamples); sIdx += 1)
            {
                var pPlane = (sIdx == 0)
                    ? samplePlanes[0]
                    : evFaceTangentPlane(context, { "face" : sf, "parameter" : extraUVSamples[sIdx - 1] });
                var nHoriz = pPlane.normal - bedCS.zAxis * dot(pPlane.normal, bedCS.zAxis);
                if (norm(nHoriz) < 1e-4)
                {
                    continue;
                }
                var nOut = normalize(nHoriz);
                var pTop = pPlane.origin + bedCS.zAxis * (zOver - pointZInCS(pPlane.origin, bedCS));
                var probe1 = pTop - bedCS.zAxis * (0.05 * millimeter) + nOut * (0.05 * millimeter);
                var probe2 = pTop - bedCS.zAxis * (0.35 * millimeter) + nOut * (0.05 * millimeter);
                if (!isQueryEmpty(context, qContainsPoint(parentOwnersQ, probe1)) ||
                    !isQueryEmpty(context, qContainsPoint(parentOwnersQ, probe2)))
                {
                    isWallAdj = true;
                    break;
                }
            }
            if (isWallAdj)
            {
                wallAdjFaces = append(wallAdjFaces, sf);
            }
        }

        // Apply -xyClearance to WALL_ADJACENT faces (batch first, face-by-face fallback)
        if (size(wallAdjFaces) > 0 && definition.xyClearance > 1e-4 * millimeter)
        {
            var batchOk = false;
            try silent
            {
                opOffsetFace(context, gid + "offWallBatch", {
                    "moveFaces" : qUnion(wallAdjFaces),
                    "offsetDistance" : -definition.xyClearance
                });
                batchOk = true;
            }
            if (!batchOk)
            {
                var failedWalls = 0;
                for (var wIdx = 0; wIdx < size(wallAdjFaces); wIdx += 1)
                {
                    var wallOk = false;
                    try silent
                    {
                        opOffsetFace(context, gid + ("offWall_" ~ wIdx), {
                            "moveFaces" : wallAdjFaces[wIdx],
                            "offsetDistance" : -definition.xyClearance
                        });
                        wallOk = true;
                    }
                    if (!wallOk)
                    {
                        failedWalls += 1;
                    }
                }
                if (failedWalls > 0)
                {
                    reportFeatureWarning(context, id, toString(failedWalls) ~ " narrow wall-adjacent face(s) could not offset by full XY clearance.");
                }
            }
        }

        // Trim top face(s) down to zSupportTop (freeEdgeOffset is deferred until AFTER Step 3 obstruction trimming so it never wraps below the bottom face)
        var topDrop = zOver - zSupportTop;
        if (topDrop > 1e-4 * millimeter)
        {
            var topFaces = findHorizontalFacesAtZ(context, qBodyType(prismQ, BodyType.SOLID), bedCS, zOver, true);
            var trimmedTop = false;
            if (size(topFaces) > 0)
            {
                try silent
                {
                    opOffsetFace(context, gid + "trimTop", {
                        "moveFaces" : qUnion(topFaces),
                        "offsetDistance" : -topDrop
                    });
                    trimmedTop = true;
                }
            }
            if (!trimmedTop)
            {
                var pbb = evBox3d(context, { "topology" : qBodyType(prismQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                var capCut = createBoxInCS(
                    context,
                    gid + "topCapCut",
                    bedCS,
                    vector(pbb.minCorner[0] - 2 * millimeter, pbb.minCorner[1] - 2 * millimeter, zSupportTop),
                    vector(pbb.maxCorner[0] + 2 * millimeter, pbb.maxCorner[1] + 2 * millimeter, zOver + 2 * millimeter)
                );
                opBoolean(context, gid + "trimTopBool", {
                    "targets" : qBodyType(prismQ, BodyType.SOLID),
                    "tools" : capCut,
                    "operationType" : BooleanOperationType.SUBTRACTION,
                    "keepTools" : false
                });
            }
        }

        // STEP 3: Lower-Body Obstruction Trimming (decoupled exact + layer-quantized bottom Z gap + stepped curved Z gap + lateral XY + floating cleanup)
        var supportQ = qBodyType(prismQ, BodyType.SOLID);
        var obsXY = max(0 * millimeter, definition.xyClearance - 0.02 * millimeter);
        if (size(nonSupportEntries) > 0 && !isQueryEmpty(context, supportQ))
        {
            trimSupportAgainstObstructions(
                context,
                gid + "obs",
                supportQ,
                nonSupportEntries,
                bedCS,
                zSupportTop,
                flh,
                lh,
                definition.bottomZGapLayers,
                obsXY,
                true,
                false
            );
        }

        supportQ = qBodyType(prismQ, BodyType.SOLID);
        if (isQueryEmpty(context, supportQ))
        {
            reportFeatureWarning(context, id, "Support body was completely removed by clearance/obstruction trimming.");
            continue;
        }

        // STEP 3A: Apply +freeEdgeOffset AFTER obstruction trimming (restrict probes to nearby bodies & reuse midpoint tangent plane)
        if (abs(definition.freeEdgeOffset) > 1e-4 * millimeter)
        {
            var probeDist = max(0.08 * millimeter, definition.xyClearance + 0.1 * millimeter);
            var supBox3A = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : bedCS });
            var nearbyPad = probeDist + 0.5 * millimeter;
            var nearbyBodies3A = [];
            for (var nse in nonSupportEntries)
            {
                var nb = nse.bounds;
                if (nb.maxCorner[0] + nearbyPad < supBox3A.minCorner[0] ||
                    nb.minCorner[0] - nearbyPad > supBox3A.maxCorner[0] ||
                    nb.maxCorner[1] + nearbyPad < supBox3A.minCorner[1] ||
                    nb.minCorner[1] - nearbyPad > supBox3A.maxCorner[1] ||
                    nb.maxCorner[2] + 0.5 * millimeter < supBox3A.minCorner[2] ||
                    nb.minCorner[2] - 0.5 * millimeter > zOver + 0.5 * millimeter)
                {
                    continue;
                }
                nearbyBodies3A = append(nearbyBodies3A, nse.body);
            }
            var nearbyNonSupportQ = (size(nearbyBodies3A) > 0) ? qUnion(nearbyBodies3A) : qNothing();

            var supFaces3AQ = qOwnedByBody(supportQ, EntityType.FACE);
            var postSideFaces = evaluateQuery(context, qSubtraction(supFaces3AQ, qParallelPlanes(supFaces3AQ, bedCS.zAxis)));
            var postFreeFaces = [];
            for (var psf in postSideFaces)
            {
                var pfp = evFaceTangentPlane(context, { "face" : psf, "parameter" : vector(0.5, 0.5) });
                if (abs(dot(pfp.normal, bedCS.zAxis)) > 0.1)
                {
                    continue;
                }
                var psBox = evBox3d(context, { "topology" : psf, "tight" : true, "cSys" : bedCS });
                if (psBox.maxCorner[2] < zSupportTop - 0.1 * millimeter)
                {
                    continue;
                }
                var blockedOut = false;
                if (!isQueryEmpty(context, nearbyNonSupportQ))
                {
                    for (var sIdx = 0; sIdx <= size(extraUVSamples); sIdx += 1)
                    {
                        var sampleP = (sIdx == 0)
                            ? pfp
                            : evFaceTangentPlane(context, { "face" : psf, "parameter" : extraUVSamples[sIdx - 1] });
                        var nH = sampleP.normal - bedCS.zAxis * dot(sampleP.normal, bedCS.zAxis);
                        if (norm(nH) < 1e-4)
                        {
                            continue;
                        }
                        var nOut = normalize(nH);
                        var pTopEdge = sampleP.origin + bedCS.zAxis * (zOver - pointZInCS(sampleP.origin, bedCS));
                        var pBotEdge = sampleP.origin + bedCS.zAxis * ((psBox.minCorner[2] + 0.15 * millimeter) - pointZInCS(sampleP.origin, bedCS));
                        var prTop1 = pTopEdge - bedCS.zAxis * (0.05 * millimeter) + nOut * (0.05 * millimeter);
                        var prTop2 = pTopEdge - bedCS.zAxis * (0.35 * millimeter) + nOut * probeDist;
                        var prMid = sampleP.origin + nOut * probeDist;
                        var prBot = pBotEdge + nOut * probeDist;
                        if (!isQueryEmpty(context, qContainsPoint(nearbyNonSupportQ, prTop1)) ||
                            !isQueryEmpty(context, qContainsPoint(nearbyNonSupportQ, prTop2)) ||
                            !isQueryEmpty(context, qContainsPoint(nearbyNonSupportQ, prMid)) ||
                            !isQueryEmpty(context, qContainsPoint(nearbyNonSupportQ, prBot)))
                        {
                            blockedOut = true;
                            break;
                        }
                    }
                }
                if (!blockedOut)
                {
                    postFreeFaces = append(postFreeFaces, psf);
                }
            }

            if (size(postFreeFaces) > 0)
            {
                var freeOk = false;
                try silent
                {
                    opOffsetFace(context, gid + "offFreeBatch", {
                        "moveFaces" : qUnion(postFreeFaces),
                        "offsetDistance" : definition.freeEdgeOffset
                    });
                    freeOk = true;
                }
                if (!freeOk)
                {
                    for (var feIdx = 0; feIdx < size(postFreeFaces); feIdx += 1)
                    {
                        try silent
                        {
                            opOffsetFace(context, gid + ("offFree_" ~ feIdx), {
                                "moveFaces" : postFreeFaces[feIdx],
                                "offsetDistance" : definition.freeEdgeOffset
                            });
                        }
                    }
                }
                if (definition.freeEdgeOffset > 0 * millimeter && size(nonSupportEntries) > 0 && !isQueryEmpty(context, supportQ))
                {
                    trimSupportAgainstObstructions(
                        context,
                        gid + "freeObs",
                        supportQ,
                        nonSupportEntries,
                        bedCS,
                        zSupportTop,
                        flh,
                        lh,
                        definition.bottomZGapLayers,
                        obsXY,
                        true,
                        true
                    );
                }
            }
        }

        supportQ = qBodyType(prismQ, BodyType.SOLID);
        if (isQueryEmpty(context, supportQ))
        {
            continue;
        }

        // STEP 3B: Conformal companion support_blocker (exact shape of support drum, lifted into overhang face, with guaranteed cleanup)
        if (definition.generateSupportBlocker)
        {
            var blkCopyId = gid + "blkCopy";
            var blkExtId = gid + "blkLiftExt";
            var blkTagged = false;
            try silent
            {
                opPattern(context, blkCopyId, {
                    "entities" : supportQ,
                    "transforms" : [identityTransform()],
                    "instanceNames" : ["blk"]
                });
                var blkQ = qCreatedBy(blkCopyId, EntityType.BODY);
                var liftDist = (zOver - zSupportTop) + 0.35 * millimeter;
                if (liftDist > 1e-4 * millimeter)
                {
                    var blkTopFaces = findHorizontalFacesAtZ(context, blkQ, bedCS, zSupportTop, true);
                    if (size(blkTopFaces) > 0)
                    {
                        var lifted = false;
                        try silent
                        {
                            opOffsetFace(context, gid + "blkLift", {
                                "moveFaces" : qUnion(blkTopFaces),
                                "offsetDistance" : liftDist
                            });
                            lifted = true;
                        }
                        if (!lifted)
                        {
                            opExtrude(context, blkExtId, {
                                "entities" : qUnion(blkTopFaces),
                                "direction" : bedCS.zAxis,
                                "endBound" : BoundingType.BLIND,
                                "endDepth" : liftDist
                            });
                            var blkExtMerged = false;
                            try silent
                            {
                                opBoolean(context, gid + "blkLiftUnion", {
                                    "tools" : qUnion([blkQ, qCreatedBy(blkExtId, EntityType.BODY)]),
                                    "operationType" : BooleanOperationType.UNION
                                });
                                blkExtMerged = true;
                            }
                            if (!blkExtMerged && !isQueryEmpty(context, qCreatedBy(blkExtId, EntityType.BODY)))
                            {
                                try silent
                                {
                                    opDeleteBodies(context, gid + "blkLiftExtClean", {
                                        "entities" : qCreatedBy(blkExtId, EntityType.BODY)
                                    });
                                }
                            }
                        }
                    }
                }
                var blkSolids = evaluateQuery(context, qBodyType(blkQ, BodyType.SOLID));
                var blkCfg = {
                    "subtype" : "support_blocker",
                    "orca_support_role" : "blocker"
                };
                if (grp.parentTid != "")
                {
                    blkCfg["orca_parent_id"] = grp.parentTid;
                }
                for (var bsIdx = 0; bsIdx < size(blkSolids); bsIdx += 1)
                {
                    tagSupportBody(
                        context,
                        blkSolids[bsIdx],
                        "blocker",
                        blkCfg,
                        "SUP_Blocker_" ~ (drumCounter + bsIdx + 1),
                        color(0.0, 0.8, 1.0, 0.15)
                    );
                }
                blkTagged = true;
            }
            if (!blkTagged)
            {
                var leakedBlk = qUnion([
                    qCreatedBy(blkCopyId, EntityType.BODY),
                    qCreatedBy(blkExtId, EntityType.BODY)
                ]);
                if (!isQueryEmpty(context, leakedBlk))
                {
                    try silent
                    {
                        opDeleteBodies(context, gid + "blkClean", { "entities" : leakedBlk });
                    }
                }
            }
        }

        // STEP 4: Slatted Top Contact Layer (configurable railLayers, single sketch + single subtraction + guaranteed cleanup)
        if (definition.enableSlattedTop)
        {
            var grooveW = definition.railPitch - definition.railWidth;
            var grooveDepth = definition.railLayers * lh;
            if (grooveW > 0.05 * millimeter && grooveDepth < zSupportTop - flh)
            {
                var railCS = coordSystem(bedCS.origin, dirRail, bedCS.zAxis);
                var rBox = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : railCS });
                var yCur = rBox.minCorner[1] + definition.railWidth;
                var yEnd = rBox.maxCorner[1];
                var xMin = rBox.minCorner[0] - 2 * millimeter;
                var xMax = rBox.maxCorner[0] + 2 * millimeter;

                if (yCur < yEnd - 0.05 * millimeter)
                {
                    var grooveCount = 0;
                    var slSkId = gid + "slatSk";
                    var slatPlane = plane(railCS.origin + railCS.zAxis * (zSupportTop - grooveDepth), railCS.zAxis, railCS.xAxis);
                    var ssk = newSketchOnPlane(context, slSkId, {
                        "sketchPlane" : slatPlane
                    });
                    while (yCur < yEnd - 0.05 * millimeter && grooveCount < 200)
                    {
                        skRectangle(ssk, "g_" ~ grooveCount, {
                            "firstCorner" : vector(xMin, yCur),
                            "secondCorner" : vector(xMax, yCur + grooveW)
                        });
                        yCur += definition.railPitch;
                        grooveCount += 1;
                    }
                    skSolve(ssk);
                    var slExtId = gid + "slatExt";
                    opExtrude(context, slExtId, {
                        "entities" : qSketchRegion(slSkId),
                        "direction" : railCS.zAxis,
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : grooveDepth + 0.5 * millimeter
                    });
                    opDeleteBodies(context, gid + "slatSkDel", {
                        "entities" : qCreatedBy(slSkId, EntityType.BODY)
                    });
                    var slatToolsQ = qCreatedBy(slExtId, EntityType.BODY);
                    try silent
                    {
                        opBoolean(context, gid + "slatSub", {
                            "targets" : supportQ,
                            "tools" : slatToolsQ,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                    if (!isQueryEmpty(context, slatToolsQ))
                    {
                        try silent
                        {
                            opDeleteBodies(context, gid + "slatClean", { "entities" : slatToolsQ });
                        }
                    }
                }
            }
        }

        // STEP 5B: 2-Layer Base Flange at drum bottom (works on Z = 0 build plate AND elevated horizontal shelves)
        supportQ = qBodyType(prismQ, BodyType.SOLID);
        var extraFlangeBodies = [];
        var trimmedBottomBodies = {};
        if (definition.enableBaseFlange)
        {
            var flBodies = evaluateQuery(context, supportQ);
            var wantOut = (definition.flangeDirection == FlangeDirection.OUTWARD || definition.flangeDirection == FlangeDirection.BOTH);
            var wantIn = (definition.flangeDirection == FlangeDirection.INWARD || definition.flangeDirection == FlangeDirection.BOTH);
            var flObsXY = max(0 * millimeter, definition.xyClearance - 0.02 * millimeter);

            for (var flIdx = 0; flIdx < size(flBodies); flIdx += 1)
            {
                var fb = flBodies[flIdx];
                var fbTid = transientQueriesToStrings([fb])[0];
                var origBox = evBox3d(context, { "topology" : fb, "tight" : true, "cSys" : bedCS });
                var zBot = origBox.minCorner[2];
                var botFlangeH = (abs(zBot) < 0.05 * millimeter) ? (flh + lh) : (2 * lh);
                if (origBox.maxCorner[2] - zBot <= botFlangeH + lh)
                {
                    continue;
                }

                var botFaces = findHorizontalFacesAtZ(context, fb, bedCS, zBot, false);
                if (size(botFaces) == 0)
                {
                    // Bottom is sloped/curved rather than a horizontal base face; skip flat flange
                    continue;
                }

                var fid = gid + ("fl_" ~ flIdx);
                var origSpanX = origBox.maxCorner[0] - origBox.minCorner[0];
                var origSpanY = origBox.maxCorner[1] - origBox.minCorner[1];

                var padQ = qNothing();
                if (wantOut)
                {
                    // Tier 1 & 2: Exact Parasolid opOffsetFace (batch, then face-by-face)
                    var padExtId = fid + "outExt";
                    try silent
                    {
                        opExtrude(context, padExtId, {
                            "entities" : qUnion(botFaces),
                            "direction" : bedCS.zAxis,
                            "endBound" : BoundingType.BLIND,
                            "endDepth" : botFlangeH
                        });
                        padQ = qCreatedBy(padExtId, EntityType.BODY);
                    }

                    var didGrow = false;
                    if (!isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)))
                    {
                        var padFacesQ = qOwnedByBody(padQ, EntityType.FACE);
                        var padSideFaces = [];
                        for (var pf in evaluateQuery(context, qSubtraction(padFacesQ, qParallelPlanes(padFacesQ, bedCS.zAxis))))
                        {
                            var pfp = evFaceTangentPlane(context, { "face" : pf, "parameter" : vector(0.5, 0.5) });
                            if (abs(dot(pfp.normal, bedCS.zAxis)) <= 0.1)
                            {
                                padSideFaces = append(padSideFaces, pf);
                            }
                        }

                        if (size(padSideFaces) > 0)
                        {
                            try silent
                            {
                                opOffsetFace(context, fid + "offBatch", {
                                    "moveFaces" : qUnion(padSideFaces),
                                    "offsetDistance" : definition.flangeWidth
                                });
                            }
                            var chkBox = evBox3d(context, { "topology" : qBodyType(padQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                            if ((chkBox.maxCorner[0] - chkBox.minCorner[0]) > origSpanX + 0.1 * millimeter ||
                                (chkBox.maxCorner[1] - chkBox.minCorner[1]) > origSpanY + 0.1 * millimeter)
                            {
                                didGrow = true;
                            }

                            if (!didGrow)
                            {
                                for (var psIdx = 0; psIdx < size(padSideFaces); psIdx += 1)
                                {
                                    var faceMoved = false;
                                    try silent
                                    {
                                        opOffsetFace(context, fid + ("offFace_" ~ psIdx), {
                                            "moveFaces" : padSideFaces[psIdx],
                                            "offsetDistance" : definition.flangeWidth
                                        });
                                        faceMoved = true;
                                    }
                                    if (!faceMoved)
                                    {
                                        try silent
                                        {
                                            opOffsetFace(context, fid + ("offFaceHalf_" ~ psIdx), {
                                                "moveFaces" : padSideFaces[psIdx],
                                                "offsetDistance" : definition.flangeWidth * 0.5
                                            });
                                        }
                                    }
                                }
                                var chkBox2 = evBox3d(context, { "topology" : qBodyType(padQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                                if ((chkBox2.maxCorner[0] - chkBox2.minCorner[0]) > origSpanX + 0.1 * millimeter ||
                                    (chkBox2.maxCorner[1] - chkBox2.minCorner[1]) > origSpanY + 0.1 * millimeter)
                                {
                                    didGrow = true;
                                }
                            }
                        }
                    }

                    // Tier 3: Guaranteed 2D beveled convex-hull outward pad fallback
                    if (!didGrow)
                    {
                        if (!isQueryEmpty(context, padQ))
                        {
                            try silent
                            {
                                opDeleteBodies(context, fid + "delUnexp", { "entities" : padQ });
                            }
                        }
                        padQ = buildExpandedFootprintPad(context, fid + "hullPad", botFaces, bedCS, zBot, definition.flangeWidth, botFlangeH);
                    }

                    // Trim outward flange cleanly away from parent/obstructing walls using cached bboxes & 8-way XY clearance
                    if (!isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)) && size(nonSupportEntries) > 0)
                    {
                        try silent
                        {
                            opBoolean(context, fid + "trimExact", {
                                "targets" : qBodyType(padQ, BodyType.SOLID),
                                "tools" : allNonSupportQ,
                                "operationType" : BooleanOperationType.SUBTRACTION,
                                "keepTools" : true
                            });
                        }
                        var flObsBottomGap = definition.bottomZGapLayers * lh;
                        if ((flObsXY > 1e-4 * millimeter || flObsBottomGap > 1e-4 * millimeter) && !isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)))
                        {
                            var pBox = evBox3d(context, { "topology" : qBodyType(padQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                            var flDirs = (flObsXY > 1e-4 * millimeter) ? build8WayXYOffsets(bedCS, flObsXY) : [];
                            for (var obI = 0; obI < size(nonSupportEntries); obI += 1)
                            {
                                var obB = nonSupportEntries[obI].body;
                                var obBox = nonSupportEntries[obI].bounds;
                                if (obBox.minCorner[2] > zBot + botFlangeH + 0.1 * millimeter ||
                                    obBox.maxCorner[2] + flObsBottomGap < zBot - 0.05 * millimeter ||
                                    obBox.maxCorner[0] + flObsXY < pBox.minCorner[0] ||
                                    obBox.minCorner[0] - flObsXY > pBox.maxCorner[0] ||
                                    obBox.maxCorner[1] + flObsXY < pBox.minCorner[1] ||
                                    obBox.minCorner[1] - flObsXY > pBox.maxCorner[1])
                                {
                                    continue;
                                }
                                if (definition.bottomZGapLayers > 0 && obBox.maxCorner[2] > zBot - flObsBottomGap + 0.02 * millimeter)
                                {
                                    for (var flStep = 1; flStep <= definition.bottomZGapLayers; flStep += 1)
                                    {
                                        if (isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)))
                                        {
                                            break;
                                        }
                                        subtractShiftedBody(
                                            context,
                                            fid + ("flUp_" ~ obI ~ "_" ~ flStep),
                                            qBodyType(padQ, BodyType.SOLID),
                                            obB,
                                            bedCS.zAxis * (flStep * lh)
                                        );
                                    }
                                }
                                if (size(flDirs) > 0 && obBox.maxCorner[2] > zBot + 0.02 * millimeter && !isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)))
                                {
                                    for (var dI = 0; dI < size(flDirs); dI += 1)
                                    {
                                        if (isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)))
                                        {
                                            break;
                                        }
                                        subtractShiftedBody(
                                            context,
                                            fid + ("flClr_" ~ obI ~ "_" ~ dI),
                                            qBodyType(padQ, BodyType.SOLID),
                                            obB,
                                            flDirs[dI]
                                        );
                                    }
                                }
                            }
                        }

                        // Remove disconnected flange fragments no longer touching the drum
                        var padFrags = evaluateQuery(context, qBodyType(padQ, BodyType.SOLID));
                        for (var pfI = 0; pfI < size(padFrags); pfI += 1)
                        {
                            try silent
                            {
                                var dFrag = evDistance(context, { "side0" : padFrags[pfI], "side1" : fb }).distance;
                                if (dFrag > 0.05 * millimeter)
                                {
                                    opDeleteBodies(context, fid + ("delFrag_" ~ pfI), { "entities" : padFrags[pfI] });
                                }
                            }
                        }
                    }
                }
                else
                {
                    // INWARD only: start from exact footprint extruded botFlangeH tall
                    var inExtId = fid + "inExt";
                    try silent
                    {
                        opExtrude(context, inExtId, {
                            "entities" : qUnion(botFaces),
                            "direction" : bedCS.zAxis,
                            "endBound" : BoundingType.BLIND,
                            "endDepth" : botFlangeH
                        });
                        padQ = qCreatedBy(inExtId, EntityType.BODY);
                    }
                }

                padQ = qBodyType(padQ, BodyType.SOLID);
                if (isQueryEmpty(context, padQ))
                {
                    continue;
                }

                if (!wantIn)
                {
                    // OUTWARD only: union directly into drum body
                    var uOk = false;
                    try silent
                    {
                        opBoolean(context, fid + "flUnion", {
                            "tools" : qUnion([fb, padQ]),
                            "operationType" : BooleanOperationType.UNION
                        });
                        uOk = true;
                    }
                    if (!uOk)
                    {
                        // If coplanar union ever fails, trim bottom botFlangeH off drum with guaranteed tool cleanup
                        var trimBotCut = qNothing();
                        try silent
                        {
                            trimBotCut = createBoxInCS(
                                context,
                                fid + "fbTrim",
                                bedCS,
                                vector(origBox.minCorner[0] - 2 * millimeter, origBox.minCorner[1] - 2 * millimeter, zBot - 0.5 * millimeter),
                                vector(origBox.maxCorner[0] + 2 * millimeter, origBox.maxCorner[1] + 2 * millimeter, zBot + botFlangeH)
                            );
                            opBoolean(context, fid + "fbTrimSub", {
                                "targets" : fb,
                                "tools" : trimBotCut,
                                "operationType" : BooleanOperationType.SUBTRACTION,
                                "keepTools" : false
                            });
                            trimmedBottomBodies[fbTid] = true;
                        }
                        if (!isQueryEmpty(context, trimBotCut))
                        {
                            try silent
                            {
                                opDeleteBodies(context, fid + "fbTrimClean", { "entities" : trimBotCut });
                            }
                        }
                        extraFlangeBodies = append(extraFlangeBodies, padQ);
                    }
                }
                else
                {
                    // INWARD or BOTH: carve hollow center ONLY if BOTH X and Y axes shrink safely retaining minimum wall thickness
                    var holeId = fid + "holeExt";
                    var minWallMargin = max(0.4 * millimeter, lw * 0.8);
                    try silent
                    {
                        opExtrude(context, holeId, {
                            "entities" : qUnion(botFaces),
                            "direction" : bedCS.zAxis,
                            "endBound" : BoundingType.BLIND,
                            "endDepth" : botFlangeH + 0.5 * millimeter
                        });
                        var holeQ = qCreatedBy(holeId, EntityType.BODY);
                        var holeFacesQ = qOwnedByBody(holeQ, EntityType.FACE);
                        var hSideFaces = [];
                        for (var hf in evaluateQuery(context, qSubtraction(holeFacesQ, qParallelPlanes(holeFacesQ, bedCS.zAxis))))
                        {
                            var hfp = evFaceTangentPlane(context, { "face" : hf, "parameter" : vector(0.5, 0.5) });
                            if (abs(dot(hfp.normal, bedCS.zAxis)) <= 0.1)
                            {
                                hSideFaces = append(hSideFaces, hf);
                            }
                        }
                        var shrank = false;
                        if (size(hSideFaces) > 0)
                        {
                            try silent
                            {
                                opOffsetFace(context, fid + "holeBatch", {
                                    "moveFaces" : qUnion(hSideFaces),
                                    "offsetDistance" : -definition.flangeWidth
                                });
                            }
                            if (!isQueryEmpty(context, qBodyType(holeQ, BodyType.SOLID)))
                            {
                                var hBox = evBox3d(context, { "topology" : qBodyType(holeQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                                if ((hBox.maxCorner[0] - hBox.minCorner[0]) > 0.2 * millimeter &&
                                    (hBox.maxCorner[1] - hBox.minCorner[1]) > 0.2 * millimeter &&
                                    hBox.minCorner[0] >= origBox.minCorner[0] + minWallMargin &&
                                    hBox.maxCorner[0] <= origBox.maxCorner[0] - minWallMargin &&
                                    hBox.minCorner[1] >= origBox.minCorner[1] + minWallMargin &&
                                    hBox.maxCorner[1] <= origBox.maxCorner[1] - minWallMargin)
                                {
                                    shrank = true;
                                }
                            }
                            if (!shrank && !isQueryEmpty(context, qBodyType(holeQ, BodyType.SOLID)))
                            {
                                for (var hsIdx = 0; hsIdx < size(hSideFaces); hsIdx += 1)
                                {
                                    try silent
                                    {
                                        opOffsetFace(context, fid + ("holeFace_" ~ hsIdx), {
                                            "moveFaces" : hSideFaces[hsIdx],
                                            "offsetDistance" : -definition.flangeWidth
                                        });
                                    }
                                }
                                if (!isQueryEmpty(context, qBodyType(holeQ, BodyType.SOLID)))
                                {
                                    var hBox2 = evBox3d(context, { "topology" : qBodyType(holeQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                                    if ((hBox2.maxCorner[0] - hBox2.minCorner[0]) > 0.2 * millimeter &&
                                        (hBox2.maxCorner[1] - hBox2.minCorner[1]) > 0.2 * millimeter &&
                                        hBox2.minCorner[0] >= origBox.minCorner[0] + minWallMargin &&
                                        hBox2.maxCorner[0] <= origBox.maxCorner[0] - minWallMargin &&
                                        hBox2.minCorner[1] >= origBox.minCorner[1] + minWallMargin &&
                                        hBox2.maxCorner[1] <= origBox.maxCorner[1] - minWallMargin)
                                    {
                                        shrank = true;
                                    }
                                }
                            }
                        }
                        if (shrank && !isQueryEmpty(context, qBodyType(holeQ, BodyType.SOLID)))
                        {
                            opBoolean(context, fid + "holeSub", {
                                "targets" : padQ,
                                "tools" : qBodyType(holeQ, BodyType.SOLID),
                                "operationType" : BooleanOperationType.SUBTRACTION,
                                "keepTools" : false
                            });
                        }
                    }
                    // Guaranteed cleanup of hollow-core tool body even if holeSub failed or drum was too narrow
                    var holeRem = qCreatedBy(holeId, EntityType.BODY);
                    if (!isQueryEmpty(context, holeRem))
                    {
                        try silent
                        {
                            opDeleteBodies(context, fid + "holeClean", { "entities" : holeRem });
                        }
                    }

                    // Trim bottom botFlangeH off drum with guaranteed cutter cleanup
                    var drumBotCut = qNothing();
                    try silent
                    {
                        drumBotCut = createBoxInCS(
                            context,
                            fid + "drumBotCut",
                            bedCS,
                            vector(origBox.minCorner[0] - 2 * millimeter, origBox.minCorner[1] - 2 * millimeter, zBot - 0.5 * millimeter),
                            vector(origBox.maxCorner[0] + 2 * millimeter, origBox.maxCorner[1] + 2 * millimeter, zBot + botFlangeH)
                        );
                        opBoolean(context, fid + "drumBotSub", {
                            "targets" : fb,
                            "tools" : drumBotCut,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                        trimmedBottomBodies[fbTid] = true;
                    }
                    if (!isQueryEmpty(context, drumBotCut))
                    {
                        try silent
                        {
                            opDeleteBodies(context, fid + "drumBotClean", { "entities" : drumBotCut });
                        }
                    }
                    extraFlangeBodies = append(extraFlangeBodies, padQ);
                }
            }
        }

        supportQ = qBodyType(prismQ, BodyType.SOLID);

        // STEP 5C: Per-Body Vertical Collapse C-Slit (lazy wall selection after Step 5B, no double flange offset, guaranteed cleanup)
        if (definition.enableCollapseSlit && !isQueryEmpty(context, supportQ))
        {
            var capStopLayers = max(definition.solidCapLayers, definition.enableSlattedTop ? (definition.railLayers + 1) : 0);
            var zSlitTop = zSupportTop - capStopLayers * lh;
            var locPt = (!isQueryEmpty(context, definition.slitLocation))
                ? evaluatePointQuery(context, definition.slitLocation)
                : undefined;

            var slitBodies = evaluateQuery(context, supportQ);
            for (var sbIdx = 0; sbIdx < size(slitBodies); sbIdx += 1)
            {
                var sb = slitBodies[sbIdx];
                var sbTid = transientQueriesToStrings([sb])[0];
                var sbBox = evBox3d(context, { "topology" : sb, "tight" : true, "cSys" : bedCS });
                var drumMinZ = sbBox.minCorner[2];
                var wasBottomTrimmed = (trimmedBottomBodies[sbTid] == true);
                var zSlitBot = drumMinZ - 0.5 * millimeter;
                var minWallH = 0 * millimeter;
                if (definition.enableBaseFlange && !wasBottomTrimmed)
                {
                    var slitFlangeH = (abs(drumMinZ) < 0.05 * millimeter) ? (flh + lh) : (2 * lh);
                    zSlitBot = drumMinZ + slitFlangeH;
                    minWallH = slitFlangeH;
                }
                if (zSlitTop <= zSlitBot + lh)
                {
                    reportFeatureWarning(context, id, "Support drum #" ~ (drumCounter + sbIdx + 1) ~ " is too short for a collapse C-slit below the solid cap.");
                    continue;
                }

                var slitFaceInfo = undefined;
                if (locPt != undefined)
                {
                    slitFaceInfo = findNearestVerticalWall(context, sb, bedCS, locPt, minWallH);
                }
                if (slitFaceInfo == undefined)
                {
                    slitFaceInfo = pickBestFreeVerticalWall(context, sb, bedCS, allNonSupportQ, minWallH);
                }
                if (slitFaceInfo != undefined)
                {
                    var outDir = slitFaceInfo.outDir;
                    var wallPt = slitFaceInfo.point;
                    var slitCS = coordSystem(
                        wallPt - bedCS.zAxis * pointZInCS(wallPt, bedCS),
                        outDir,
                        bedCS.zAxis
                    );
                    var cutIn = max(3 * lw, 2.5 * millimeter);
                    var cutOut = 3.0 * millimeter;
                    var halfW = definition.slitWidth / 2;
                    var slitCutter = qNothing();
                    try silent
                    {
                        slitCutter = createBoxInCS(
                            context,
                            gid + ("slitCut_" ~ sbIdx),
                            slitCS,
                            vector(-cutIn, -halfW, zSlitBot),
                            vector(cutOut, halfW, zSlitTop)
                        );
                        opBoolean(context, gid + ("slitSub_" ~ sbIdx), {
                            "targets" : sb,
                            "tools" : slitCutter,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                    if (!isQueryEmpty(context, slitCutter))
                    {
                        try silent
                        {
                            opDeleteBodies(context, gid + ("slitClean_" ~ sbIdx), { "entities" : slitCutter });
                        }
                    }
                }
            }
        }

        // Tag any non-overlapping INWARD / BOTH 2-layer solid base flange rings
        if (size(extraFlangeBodies) > 0)
        {
            var flangeColor = color(0.95, 0.42, 0.0, 0.55);
            var flangeCfg = {
                "subtype" : "normal_part",
                "wall_loops" : "1",
                "bottom_shell_layers" : "2",
                "top_shell_layers" : "2",
                "sparse_infill_density" : "100%",
                "enable_support" : "0",
                "orca_support_role" : "base_flange"
            };
            if (grp.parentTid != "")
            {
                flangeCfg["orca_parent_id"] = grp.parentTid;
            }
            var flTagIdx = 0;
            for (var efQ in extraFlangeBodies)
            {
                for (var efSolid in evaluateQuery(context, qBodyType(efQ, BodyType.SOLID)))
                {
                    flTagIdx += 1;
                    tagSupportBody(context, efSolid, "base_flange", flangeCfg, "SUP_Flange_" ~ (drumCounter + flTagIdx), flangeColor);
                }
            }
        }

        // STEP 5E: Optional Multi-Material Split Interface Cap & Orca Tagging
        var finalBodies = evaluateQuery(context, qBodyType(prismQ, BodyType.SOLID));
        var drumColor = color(1.0, 0.55, 0.0, 0.45);
        var capColor = color(0.88, 0.18, 0.72, 0.55);

        var drumCfg = {
            "subtype" : "normal_part",
            "wall_loops" : toString(round(definition.wallLoops)),
            "bottom_shell_layers" : "0",
            "top_shell_layers" : toString(round(definition.solidCapLayers)),
            "sparse_infill_pattern" : "lightning",
            "sparse_infill_density" : toString(round(definition.infillDensity)) ~ "%",
            "enable_support" : "0",
            "orca_support_role" : "smart_drum"
        };
        if (grp.parentTid != "")
        {
            drumCfg["orca_parent_id"] = grp.parentTid;
        }

        for (var fbIdx = 0; fbIdx < size(finalBodies); fbIdx += 1)
        {
            drumCounter += 1;
            var bodyQ = finalBodies[fbIdx];
            var bodyBox = evBox3d(context, { "topology" : bodyQ, "tight" : true, "cSys" : bedCS });

            // Slenderness diagnostic warning
            var height = bodyBox.maxCorner[2] - bodyBox.minCorner[2];
            var minXY = min(bodyBox.maxCorner[0] - bodyBox.minCorner[0], bodyBox.maxCorner[1] - bodyBox.minCorner[1]);
            if (minXY > 1e-4 * millimeter && (height / minXY) > 6.0 && !definition.enableBaseFlange)
            {
                reportFeatureWarning(context, id, "SUP_Drum_" ~ drumCounter ~ " is slender (height/width > 6.0). Consider enabling the 2-layer base flange.");
            }

            // Split interface cap guarded below slatted rail grooves so cap stays one continuous intact deck
            var zSplit = zSupportTop - 2 * lh;
            if (definition.enableSlattedTop)
            {
                zSplit = min(zSplit, zSupportTop - definition.railLayers * lh - lh);
            }
            var capSplitOk = false;
            var capTaggedQ = qNothing();
            if (definition.splitInterfaceCap && zSplit > bodyBox.minCorner[2] + 2 * lh)
            {
                var capCopyId = gid + ("capCopy_" ~ fbIdx);
                var lowCut = qNothing();
                var hiCut = qNothing();
                try silent
                {
                    opPattern(context, capCopyId, {
                        "entities" : bodyQ,
                        "transforms" : [identityTransform()],
                        "instanceNames" : ["cap_" ~ fbIdx]
                    });
                    var capQ = qCreatedBy(capCopyId, EntityType.BODY);

                    lowCut = createBoxInCS(
                        context,
                        gid + ("capLowCut_" ~ fbIdx),
                        bedCS,
                        vector(bodyBox.minCorner[0] - 2 * millimeter, bodyBox.minCorner[1] - 2 * millimeter, bodyBox.minCorner[2] - 2 * millimeter),
                        vector(bodyBox.maxCorner[0] + 2 * millimeter, bodyBox.maxCorner[1] + 2 * millimeter, zSplit)
                    );
                    opBoolean(context, gid + ("capTrim_" ~ fbIdx), {
                        "targets" : capQ,
                        "tools" : lowCut,
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });

                    var capSolids = qBodyType(capQ, BodyType.SOLID);
                    if (!isQueryEmpty(context, capSolids))
                    {
                        hiCut = createBoxInCS(
                            context,
                            gid + ("drumHiCut_" ~ fbIdx),
                            bedCS,
                            vector(bodyBox.minCorner[0] - 2 * millimeter, bodyBox.minCorner[1] - 2 * millimeter, zSplit),
                            vector(bodyBox.maxCorner[0] + 2 * millimeter, bodyBox.maxCorner[1] + 2 * millimeter, zSupportTop + 2 * millimeter)
                        );
                        opBoolean(context, gid + ("drumTrim_" ~ fbIdx), {
                            "targets" : bodyQ,
                            "tools" : hiCut,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });

                        var capLayersCount = max(2, round((zSupportTop - zSplit) / lh));
                        var capCfg = {
                            "subtype" : "normal_part",
                            "extruder" : toString(round(definition.interfaceExtruder)),
                            "wall_loops" : "1",
                            "bottom_shell_layers" : "0",
                            "top_shell_layers" : toString(capLayersCount),
                            "sparse_infill_density" : "100%",
                            "enable_support" : "0",
                            "orca_support_role" : "interface_cap"
                        };
                        if (grp.parentTid != "")
                        {
                            capCfg["orca_parent_id"] = grp.parentTid;
                        }
                        tagSupportBody(context, capSolids, "interface_cap", capCfg, "SUP_Cap_" ~ drumCounter, capColor);
                        capSplitOk = true;
                        capTaggedQ = capSolids;
                    }
                }
                if (!isQueryEmpty(context, lowCut))
                {
                    try silent
                    {
                        opDeleteBodies(context, gid + ("capLowClean_" ~ fbIdx), { "entities" : lowCut });
                    }
                }
                if (!isQueryEmpty(context, hiCut))
                {
                    try silent
                    {
                        opDeleteBodies(context, gid + ("drumHiClean_" ~ fbIdx), { "entities" : hiCut });
                    }
                }
                if (!capSplitOk && !isQueryEmpty(context, qCreatedBy(capCopyId, EntityType.BODY)))
                {
                    try silent
                    {
                        opDeleteBodies(context, gid + ("capFailClean_" ~ fbIdx), { "entities" : qCreatedBy(capCopyId, EntityType.BODY) });
                    }
                }
            }

            // Debug highlight surviving top contact rails in green (after drumTrim_ so faces are live)
            var topDebugTarget = capSplitOk ? capTaggedQ : bodyQ;
            var railTopFaces = findHorizontalFacesAtZ(context, topDebugTarget, bedCS, zSupportTop, true);
            if (size(railTopFaces) > 0)
            {
                addDebugEntities(context, qUnion(railTopFaces), DebugColor.GREEN);
            }

            if (!isQueryEmpty(context, qBodyType(bodyQ, BodyType.SOLID)))
            {
                tagSupportBody(context, qBodyType(bodyQ, BodyType.SOLID), "smart_drum", drumCfg, "SUP_Drum_" ~ drumCounter, drumColor);
            }
        }
    }
}


// =============================================================================
// OBSTRUCTION TRIMMING & BOTTOM Z-GAP HELPERS
// =============================================================================

/**
 * Pattern a single shifted copy of `toolBody`, subtract it from `targetsQ`,
 * and unconditionally delete the temporary copy if subtraction fails or has no overlap.
 */
function subtractShiftedBody(context is Context, id is Id, targetsQ is Query, toolBody is Query, shiftVec is Vector)
{
    if (isQueryEmpty(context, targetsQ))
    {
        return;
    }
    var patId = id + "pat";
    try silent
    {
        opPattern(context, patId, {
            "entities" : toolBody,
            "transforms" : [transform(shiftVec)],
            "instanceNames" : ["s"]
        });
    }
    var copyQ = qCreatedBy(patId, EntityType.BODY);
    if (isQueryEmpty(context, copyQ))
    {
        return;
    }
    try silent
    {
        opBoolean(context, id + "sub", {
            "targets" : targetsQ,
            "tools" : copyQ,
            "operationType" : BooleanOperationType.SUBTRACTION,
            "keepTools" : false
        });
    }
    if (!isQueryEmpty(context, copyQ))
    {
        try silent
        {
            opDeleteBodies(context, id + "clean", {
                "entities" : copyQ
            });
        }
    }
}

/**
 * Directly lift horizontal downward-facing (-Z) bottom faces of `supportQ` above obstructions
 * to the exact layer-quantized Z height (and at least `bottomZGapLayers * lh` physical clearance).
 * Completely immune to complex topology (fillets/chamfers/holes) on the obstructing part.
 */
function liftHorizontalBottomFacesToGap(
    context is Context,
    id is Id,
    supportQ is Query,
    obsUnionQ is Query,
    bedCS is CoordSystem,
    zSupportTop is ValueWithUnits,
    flh is ValueWithUnits,
    lh is ValueWithUnits,
    bottomZGapLayers is number,
    requireTouchingObs is boolean
) returns map
{
    var solids = evaluateQuery(context, qBodyType(supportQ, BodyType.SOLID));
    if (size(solids) == 0)
    {
        return { "liftedCount" : 0, "failedCount" : 0 };
    }

    var probeUVs = [
        vector(0.5, 0.5),
        vector(0.25, 0.25),
        vector(0.75, 0.75),
        vector(0.25, 0.75),
        vector(0.75, 0.25)
    ];

    // Pre-filter planar horizontal faces with qParallelPlanes to avoid evaluating side/curved faces
    var horizFaces = evaluateQuery(context, qParallelPlanes(qOwnedByBody(qUnion(solids), EntityType.FACE), bedCS.zAxis));
    var candidates = [];
    for (var f in horizFaces)
    {
        var fp = undefined;
        try silent
        {
            fp = evPlane(context, { "face" : f });
        }
        if (fp == undefined)
        {
            continue;
        }
        if (dot(fp.normal, -bedCS.zAxis) <= 0.99)
        {
            continue;
        }
        var zShelf = pointZInCS(fp.origin, bedCS);
        if (zShelf <= 0.02 * millimeter || zShelf >= zSupportTop - 1e-4 * millimeter)
        {
            continue;
        }
        var nShelf = lastSlicedLayerBelow(zShelf, flh, lh);
        var zTargetBot = layerTopZ(nShelf + bottomZGapLayers, flh, lh);
        var minPhysBot = zShelf + bottomZGapLayers * lh;
        if (minPhysBot > zTargetBot)
        {
            zTargetBot = minPhysBot;
        }
        var liftDist = zTargetBot - zShelf;
        if (liftDist <= 1e-4 * millimeter)
        {
            continue;
        }
        if (requireTouchingObs && !isQueryEmpty(context, obsUnionQ))
        {
            var touching = false;
            for (var uv in probeUVs)
            {
                try silent
                {
                    var tp = evFaceTangentPlane(context, { "face" : f, "parameter" : uv });
                    if (isQueryEmpty(context, qContainsPoint(f, tp.origin)))
                    {
                        continue;
                    }
                    var pBelow = tp.origin - bedCS.zAxis * (0.02 * millimeter);
                    var pAbove = tp.origin + bedCS.zAxis * (0.02 * millimeter);
                    if (!isQueryEmpty(context, qContainsPoint(obsUnionQ, pBelow)) &&
                        isQueryEmpty(context, qContainsPoint(obsUnionQ, pAbove)))
                    {
                        touching = true;
                        break;
                    }
                }
            }
            if (!touching)
            {
                continue;
            }
        }
        candidates = append(candidates, {
            "face" : f,
            "zShelf" : zShelf,
            "zTargetBot" : zTargetBot,
            "liftDist" : liftDist
        });
    }

    if (size(candidates) == 0)
    {
        return { "liftedCount" : 0, "failedCount" : 0 };
    }

    // Lift highest shelves first so lower stepped shelves never collide with upper ones during opOffsetFace
    candidates = sort(candidates, function(a, b)
    {
        if (a.zShelf > b.zShelf)
        {
            return -1;
        }
        if (a.zShelf < b.zShelf)
        {
            return 1;
        }
        return 0;
    });

    var liftedCount = 0;
    var failedCount = 0;

    for (var cIdx = 0; cIdx < size(candidates); cIdx += 1)
    {
        var c = candidates[cIdx];
        if (isQueryEmpty(context, c.face))
        {
            continue;
        }
        var curPlane = undefined;
        try silent
        {
            curPlane = evPlane(context, { "face" : c.face });
        }
        if (curPlane == undefined || abs(pointZInCS(curPlane.origin, bedCS) - c.zShelf) > 0.02 * millimeter)
        {
            continue;
        }

        var ownerBody = qOwnerBody(c.face);
        if (isQueryEmpty(context, ownerBody))
        {
            continue;
        }
        var ownerBox = evBox3d(context, { "topology" : ownerBody, "tight" : true, "cSys" : bedCS });
        var isLowestFace = abs(ownerBox.minCorner[2] - c.zShelf) < 0.02 * millimeter;

        // If lifting leaves less than half a layer below zSupportTop and this is the sole bottom, remove the body
        if (c.zTargetBot >= zSupportTop - 0.5 * lh && isLowestFace)
        {
            try silent
            {
                opDeleteBodies(context, id + ("delThin_" ~ cIdx), {
                    "entities" : ownerBody
                });
                liftedCount += 1;
            }
            continue;
        }

        var lifted = false;

        // Tier 1: Direct inward opOffsetFace on the support's own simple bottom face (self-verified)
        if (c.zTargetBot < zSupportTop - 0.5 * lh)
        {
            try silent
            {
                opOffsetFace(context, id + ("offBot_" ~ cIdx), {
                    "moveFaces" : c.face,
                    "offsetDistance" : -c.liftDist
                });
                var afterPlane = evPlane(context, { "face" : c.face });
                if (pointZInCS(afterPlane.origin, bedCS) >= c.zTargetBot - 0.02 * millimeter)
                {
                    lifted = true;
                }
            }
        }

        // Tier 2: Clean wide box subtraction when face is at the lowest Z of its body
        if (!lifted && isLowestFace)
        {
            var boxId = id + ("boxCut_" ~ cIdx);
            var boxQ = qNothing();
            try silent
            {
                boxQ = createBoxInCS(
                    context,
                    boxId,
                    bedCS,
                    vector(ownerBox.minCorner[0] - 2 * millimeter, ownerBox.minCorner[1] - 2 * millimeter, c.zShelf - 0.5 * millimeter),
                    vector(ownerBox.maxCorner[0] + 2 * millimeter, ownerBox.maxCorner[1] + 2 * millimeter, c.zTargetBot)
                );
                opBoolean(context, id + ("boxSub_" ~ cIdx), {
                    "targets" : ownerBody,
                    "tools" : boxQ,
                    "operationType" : BooleanOperationType.SUBTRACTION,
                    "keepTools" : false
                });
                lifted = true;
            }
            if (!isQueryEmpty(context, boxQ))
            {
                try silent
                {
                    opDeleteBodies(context, id + ("boxClean_" ~ cIdx), { "entities" : boxQ });
                }
            }
        }

        // Tier 3: Stepped-bottom fallback — extrude the bottom face upward by liftDist and subtract
        if (!lifted)
        {
            var extId = id + ("extCut_" ~ cIdx);
            var cutQ = qNothing();
            try silent
            {
                opExtrude(context, extId, {
                    "entities" : c.face,
                    "direction" : bedCS.zAxis,
                    "endBound" : BoundingType.BLIND,
                    "endDepth" : c.liftDist + 0.05 * millimeter
                });
                cutQ = qCreatedBy(extId, EntityType.BODY);
                opTransform(context, id + ("extShift_" ~ cIdx), {
                    "bodies" : cutQ,
                    "transform" : transform(-bedCS.zAxis * (0.05 * millimeter))
                });
                opBoolean(context, id + ("extSub_" ~ cIdx), {
                    "targets" : ownerBody,
                    "tools" : cutQ,
                    "operationType" : BooleanOperationType.SUBTRACTION,
                    "keepTools" : false
                });
                lifted = true;
            }
            if (!isQueryEmpty(context, cutQ))
            {
                try silent
                {
                    opDeleteBodies(context, id + ("extClean_" ~ cIdx), { "entities" : cutQ });
                }
            }
        }

        if (lifted)
        {
            liftedCount += 1;
        }
        else
        {
            failedCount += 1;
        }
    }

    return { "liftedCount" : liftedCount, "failedCount" : failedCount };
}

/**
 * Decoupled obstruction trimming:
 *  - Stage A: Exact obstruction subtraction
 *  - Stage B: Independent lateral XY clearance (8-way cardinal + 45 deg diagonal fallback)
 *  - Stage C1: Direct layer-quantized bottom-face lift on horizontal shelves
 *  - Stage C2: Stepped +Z upward-shift subtractions (skipped when Stage C1 already lifted all horizontal contacts cleanly)
 *  - Stage D: Disconnected floating-fragment cleanup
 */
function trimSupportAgainstObstructions(
    context is Context,
    id is Id,
    supportQ is Query,
    nonSupportEntries is array,
    bedCS is CoordSystem,
    zSupportTop is ValueWithUnits,
    flh is ValueWithUnits,
    lh is ValueWithUnits,
    bottomZGapLayers is number,
    obsXY is ValueWithUnits,
    applyXY is boolean,
    requireTouchingObs is boolean
)
{
    if (size(nonSupportEntries) == 0 || isQueryEmpty(context, supportQ))
    {
        return;
    }

    var sBox = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : bedCS });
    var obsBottomGap = bottomZGapLayers * lh;
    var xyPad = applyXY ? obsXY : 0 * millimeter;

    // Filter against pre-cached non-support bounding boxes
    var overlappingObs = [];
    for (var bIdx = 0; bIdx < size(nonSupportEntries); bIdx += 1)
    {
        var bBox = nonSupportEntries[bIdx].bounds;
        if (bBox.maxCorner[0] + xyPad < sBox.minCorner[0] ||
            bBox.minCorner[0] - xyPad > sBox.maxCorner[0] ||
            bBox.maxCorner[1] + xyPad < sBox.minCorner[1] ||
            bBox.minCorner[1] - xyPad > sBox.maxCorner[1] ||
            bBox.maxCorner[2] + obsBottomGap < sBox.minCorner[2] ||
            bBox.minCorner[2] > sBox.maxCorner[2])
        {
            continue;
        }
        overlappingObs = append(overlappingObs, nonSupportEntries[bIdx]);
    }

    if (size(overlappingObs) == 0)
    {
        return;
    }

    // Stage A: Exact obstruction subtraction
    var obsBodies = [];
    for (var oIdx = 0; oIdx < size(overlappingObs); oIdx += 1)
    {
        obsBodies = append(obsBodies, overlappingObs[oIdx].body);
        if (isQueryEmpty(context, supportQ))
        {
            return;
        }
        try silent
        {
            opBoolean(context, id + ("exact_" ~ oIdx), {
                "targets" : supportQ,
                "tools" : overlappingObs[oIdx].body,
                "operationType" : BooleanOperationType.SUBTRACTION,
                "keepTools" : true
            });
        }
    }

    if (isQueryEmpty(context, supportQ))
    {
        return;
    }

    // Stage B: Decoupled lateral XY clearance (never interferes with bottom Z gap)
    if (applyXY && obsXY > 1e-4 * millimeter && !isQueryEmpty(context, supportQ))
    {
        var xyDirs = build8WayXYOffsets(bedCS, obsXY);
        for (var oIdx = 0; oIdx < size(overlappingObs); oIdx += 1)
        {
            if (isQueryEmpty(context, supportQ))
            {
                return;
            }
            var curSBox = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : bedCS });
            var bBox = overlappingObs[oIdx].bounds;
            if (bBox.maxCorner[2] <= curSBox.minCorner[2] + 1e-4 * millimeter ||
                bBox.minCorner[2] >= curSBox.maxCorner[2] - 1e-4 * millimeter)
            {
                continue;
            }

            // Try local side-face offset on a copy of obsB (only non-horizontal faces near supportQ)
            var xyWorked = false;
            var copyId = id + ("xyCopy_" ~ oIdx);
            try silent
            {
                opPattern(context, copyId, {
                    "entities" : overlappingObs[oIdx].body,
                    "transforms" : [identityTransform()],
                    "instanceNames" : ["xy_" ~ oIdx]
                });
                var cutterBody = qCreatedBy(copyId, EntityType.BODY);
                var cutterFacesQ = qOwnedByBody(cutterBody, EntityType.FACE);
                var cFaces = evaluateQuery(context, qSubtraction(cutterFacesQ, qParallelPlanes(cutterFacesQ, bedCS.zAxis)));
                var sideCFaces = [];
                var hasSlopedNear = false;
                for (var cf in cFaces)
                {
                    var cfBox = evBox3d(context, { "topology" : cf, "tight" : true, "cSys" : bedCS });
                    if (cfBox.maxCorner[0] + obsXY + 1 * millimeter < curSBox.minCorner[0] ||
                        cfBox.minCorner[0] - obsXY - 1 * millimeter > curSBox.maxCorner[0] ||
                        cfBox.maxCorner[1] + obsXY + 1 * millimeter < curSBox.minCorner[1] ||
                        cfBox.minCorner[1] - obsXY - 1 * millimeter > curSBox.maxCorner[1] ||
                        cfBox.maxCorner[2] < curSBox.minCorner[2] - 0.5 * millimeter ||
                        cfBox.minCorner[2] > curSBox.maxCorner[2] + 0.5 * millimeter)
                    {
                        continue;
                    }
                    var cfp = evFaceTangentPlane(context, { "face" : cf, "parameter" : vector(0.5, 0.5) });
                    var dz = dot(cfp.normal, bedCS.zAxis);
                    if (abs(dz) <= 0.1)
                    {
                        sideCFaces = append(sideCFaces, cf);
                    }
                    else if (abs(dz) < 0.99)
                    {
                        hasSlopedNear = true;
                    }
                }
                if (size(sideCFaces) > 0 && !hasSlopedNear)
                {
                    opOffsetFace(context, id + ("xySide_" ~ oIdx), {
                        "moveFaces" : qUnion(sideCFaces),
                        "offsetDistance" : obsXY
                    });
                    opBoolean(context, id + ("xySub_" ~ oIdx), {
                        "targets" : supportQ,
                        "tools" : cutterBody,
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });
                    xyWorked = true;
                }
            }
            var leftoverCopy = qCreatedBy(copyId, EntityType.BODY);
            if (!isQueryEmpty(context, leftoverCopy))
            {
                try silent
                {
                    opDeleteBodies(context, id + ("xyClean_" ~ oIdx), { "entities" : leftoverCopy });
                }
            }

            if (!xyWorked)
            {
                for (var dI = 0; dI < size(xyDirs); dI += 1)
                {
                    if (isQueryEmpty(context, supportQ))
                    {
                        return;
                    }
                    subtractShiftedBody(
                        context,
                        id + ("xyFb_" ~ oIdx ~ "_" ~ dI),
                        supportQ,
                        overlappingObs[oIdx].body,
                        xyDirs[dI]
                    );
                }
            }
        }
    }

    if (isQueryEmpty(context, supportQ))
    {
        return;
    }

    var obsUnionQ = qUnion(obsBodies);

    // Stage C1: Direct layer-quantized bottom-face lift on horizontal obstruction shelves
    var c1Res = liftHorizontalBottomFacesToGap(
        context,
        id + "liftBot",
        supportQ,
        obsUnionQ,
        bedCS,
        zSupportTop,
        flh,
        lh,
        bottomZGapLayers,
        requireTouchingObs
    );

    if (isQueryEmpty(context, supportQ))
    {
        return;
    }

    // Check if Stage C2 is still needed (skip expensive shifted booleans when Stage C1 lifted all contacts cleanly
    // and no non-horizontal downward-facing curved/sloped imprint remains on supportQ)
    var needStageC2 = true;
    if (c1Res.liftedCount > 0 && c1Res.failedCount == 0)
    {
        var supFacesC2Q = qOwnedByBody(supportQ, EntityType.FACE);
        var nonHorizC2 = evaluateQuery(context, qSubtraction(supFacesC2Q, qParallelPlanes(supFacesC2Q, bedCS.zAxis)));
        var hasSlopedBottom = false;
        for (var nhf in nonHorizC2)
        {
            var nhp = evFaceTangentPlane(context, { "face" : nhf, "parameter" : vector(0.5, 0.5) });
            var nz = dot(nhp.normal, bedCS.zAxis);
            if (nz < -0.1 && nz > -0.99)
            {
                hasSlopedBottom = true;
                break;
            }
        }
        if (!hasSlopedBottom)
        {
            needStageC2 = false;
        }
    }

    // Stage C2: Stepped +Z upward shifts (guaranteed bottom Z gap above curved, cylindrical, sloped, filleted, or thin obstructions)
    if (needStageC2 && bottomZGapLayers > 0 && obsBottomGap > 1e-4 * millimeter)
    {
        for (var oIdx = 0; oIdx < size(overlappingObs); oIdx += 1)
        {
            if (isQueryEmpty(context, supportQ))
            {
                return;
            }
            var curSBox = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : bedCS });
            var bBox = overlappingObs[oIdx].bounds;
            if (bBox.maxCorner[2] + obsBottomGap <= curSBox.minCorner[2] + 1e-4 * millimeter)
            {
                continue;
            }
            for (var step = 1; step <= bottomZGapLayers; step += 1)
            {
                if (isQueryEmpty(context, supportQ))
                {
                    return;
                }
                var zShift = step * lh;
                if (bBox.maxCorner[2] + zShift <= curSBox.minCorner[2] + 1e-4 * millimeter)
                {
                    continue;
                }
                subtractShiftedBody(
                    context,
                    id + ("up_" ~ oIdx ~ "_" ~ step),
                    supportQ,
                    overlappingObs[oIdx].body,
                    bedCS.zAxis * zShift
                );
            }
        }
    }

    // Stage D: Delete disconnected fragments that no longer touch zSupportTop
    var frags = evaluateQuery(context, qBodyType(supportQ, BodyType.SOLID));
    for (var fI = 0; fI < size(frags); fI += 1)
    {
        var fbb = evBox3d(context, { "topology" : frags[fI], "tight" : true, "cSys" : bedCS });
        if (fbb.maxCorner[2] < zSupportTop - 0.5 * lh)
        {
            try silent
            {
                opDeleteBodies(context, id + ("delFrag_" ~ fI), {
                    "entities" : frags[fI]
                });
            }
        }
    }
}


// =============================================================================
// FACE & POINT QUERY HELPERS
// =============================================================================

function findHorizontalFacesAtZ(context is Context, bodiesQ is Query, bedCS is CoordSystem, targetZ is ValueWithUnits, upward is boolean) returns array
{
    var faces = evaluateQuery(context, qParallelPlanes(qOwnedByBody(bodiesQ, EntityType.FACE), bedCS.zAxis));
    var out = [];
    var targetDir = upward ? bedCS.zAxis : -bedCS.zAxis;
    for (var f in faces)
    {
        var fp = undefined;
        try silent
        {
            fp = evPlane(context, { "face" : f });
        }
        if (fp == undefined)
        {
            continue;
        }
        if (dot(fp.normal, targetDir) > 0.99 && abs(pointZInCS(fp.origin, bedCS) - targetZ) < 0.05 * millimeter)
        {
            out = append(out, f);
        }
    }
    return out;
}

function evaluatePointQuery(context is Context, q is Query)
{
    try silent
    {
        return evVertexPoint(context, { "vertex" : q });
    }
    try silent
    {
        return evMateConnector(context, { "mateConnector" : q }).origin;
    }
    try silent
    {
        var bb = evBox3d(context, { "topology" : q, "tight" : true });
        return (bb.minCorner + bb.maxCorner) / 2;
    }
    return undefined;
}

function pickBestFreeVerticalWall(context is Context, bodiesQ is Query, bedCS is CoordSystem, nonSupportQ is Query, minHeight is ValueWithUnits)
{
    var allFacesQ = qOwnedByBody(bodiesQ, EntityType.FACE);
    var faces = evaluateQuery(context, qSubtraction(allFacesQ, qParallelPlanes(allFacesQ, bedCS.zAxis)));
    var bestFree = undefined;
    var bestFreeScore = -1 * millimeter;
    var bestAny = undefined;
    var bestAnyScore = -1 * millimeter;

    for (var f in faces)
    {
        var fp = evFaceTangentPlane(context, { "face" : f, "parameter" : vector(0.5, 0.5) });
        if (abs(dot(fp.normal, bedCS.zAxis)) > 0.1)
        {
            continue;
        }
        var fbb = evBox3d(context, { "topology" : f, "tight" : true, "cSys" : bedCS });
        var h = fbb.maxCorner[2] - fbb.minCorner[2];
        if (h <= minHeight + 0.5 * millimeter)
        {
            continue;
        }
        var span = norm(vector(fbb.maxCorner[0] - fbb.minCorner[0], fbb.maxCorner[1] - fbb.minCorner[1], 0 * millimeter));
        var nHoriz = fp.normal - bedCS.zAxis * dot(fp.normal, bedCS.zAxis);
        if (norm(nHoriz) < 1e-4)
        {
            continue;
        }
        var outDir = normalize(nHoriz);
        var info = {
            "face" : f,
            "point" : fp.origin,
            "outDir" : outDir
        };

        // Check if outward side is free of parent/obstructing bodies
        var isFree = true;
        if (!isQueryEmpty(context, nonSupportQ))
        {
            var probe = fp.origin + outDir * (1.5 * millimeter);
            if (!isQueryEmpty(context, qContainsPoint(nonSupportQ, probe)))
            {
                isFree = false;
            }
        }

        if (isFree && span > bestFreeScore)
        {
            bestFreeScore = span;
            bestFree = info;
        }
        if (span > bestAnyScore)
        {
            bestAnyScore = span;
            bestAny = info;
        }
    }
    return (bestFree != undefined) ? bestFree : bestAny;
}

function findNearestVerticalWall(context is Context, bodiesQ is Query, bedCS is CoordSystem, locPt is Vector, minHeight is ValueWithUnits)
{
    var allFacesQ = qOwnedByBody(bodiesQ, EntityType.FACE);
    var faces = evaluateQuery(context, qSubtraction(allFacesQ, qParallelPlanes(allFacesQ, bedCS.zAxis)));
    var best = undefined;
    var bestDist = 1e6 * millimeter;

    for (var f in faces)
    {
        var fp = evFaceTangentPlane(context, { "face" : f, "parameter" : vector(0.5, 0.5) });
        if (abs(dot(fp.normal, bedCS.zAxis)) > 0.1)
        {
            continue;
        }
        var fbb = evBox3d(context, { "topology" : f, "tight" : true, "cSys" : bedCS });
        if (fbb.maxCorner[2] - fbb.minCorner[2] <= minHeight + 0.5 * millimeter)
        {
            continue;
        }
        try silent
        {
            var dRes = evDistance(context, { "side0" : locPt, "side1" : f });
            if (dRes.distance < bestDist)
            {
                var hitPlane = evFaceTangentPlane(context, { "face" : f, "parameter" : dRes.sides[1].parameter });
                var nHoriz = hitPlane.normal - bedCS.zAxis * dot(hitPlane.normal, bedCS.zAxis);
                if (norm(nHoriz) > 1e-4)
                {
                    bestDist = dRes.distance;
                    best = {
                        "face" : f,
                        "point" : hitPlane.origin,
                        "outDir" : normalize(nHoriz)
                    };
                }
            }
        }
    }
    return best;
}
