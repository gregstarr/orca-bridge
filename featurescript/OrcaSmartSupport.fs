FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * OrcaSmartSupport (Hybrid CAD + Orca Slicer Custom Support Toolkit)
 *
 * Core Architectural Pattern ("Smart Drum"):
 *  - FeatureScript owns geometric precision:
 *      * Bed coordinate frame + deterministic mid-plane Z-quantization (with firstLayerHeight)
 *      * Extrude-first, edge-aware opOffsetFace (inset from vertical walls, flush/extended on free edges)
 *      * Lower-body obstruction trimming with bottomZGapLayers and floating-island cleanup
 *      * Configurable slatted top contact rails perpendicular to overhang bridge span
 *      * 2-layer bed flange (OUTWARD/INWARD/BOTH), vertical collapse C-slit, self-supporting
 *        plier pull-tab, optional multi-material split interface cap, and conformal support_blocker
 *      * Automatic orca_config attribute tagging + deterministic naming + viewport diagnostics
 *  - Orca Slicer owns internal hollowing & roof leveling via orca_config:
 *      * wall_loops = 1, bottom_shell_layers = 0, top_shell_layers = solidCapLayers,
 *        sparse_infill_pattern = "lightning" (15%), enable_support = "0"
 *
 * Secondary Modes:
 *  - SACRIFICIAL_BRIDGE: 1-layer sacrificial bridge membrane across floating counterbore holes
 *  - ANTI_WOBBLE_FIN: Conformal curved-wall-safe stability buttress with micro tear-tabs
 */

export enum SupportMode
{
    annotation { "Name" : "Smart Drum" }
    SMART_DRUM,
    annotation { "Name" : "Sacrificial Bridge" }
    SACRIFICIAL_BRIDGE,
    annotation { "Name" : "Anti-Wobble Fin" }
    ANTI_WOBBLE_FIN
}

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

const FIN_REACH_BOUNDS = {
    (millimeter) : [4.0, 15.0, 100.0]
} as LengthBoundSpec;

const FIN_TAB_PITCH_BOUNDS = {
    (millimeter) : [5.0, 12.0, 50.0]
} as LengthBoundSpec;

const FIN_THICK_MULT_BOUNDS = {
    (unitless) : [1, 2, 4]
} as IntegerBoundSpec;

annotation { "Feature Type Name" : "Orca Smart Support" }
export const orcaSmartSupport = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Support Mode", "Default" : SupportMode.SMART_DRUM, "UIHint" : UIHint.HORIZONTAL_ENUM }
        definition.supportMode is SupportMode;

        // ----- Mode-specific primary selection -----
        if (definition.supportMode == SupportMode.SMART_DRUM)
        {
            annotation { "Name" : "Overhang faces (horizontal -Z)", "Filter" : EntityType.FACE }
            definition.overhangFaces is Query;
        }
        else if (definition.supportMode == SupportMode.SACRIFICIAL_BRIDGE)
        {
            annotation { "Name" : "Floating hole edges (counterbore openings)", "Filter" : EntityType.EDGE }
            definition.bridgeEdges is Query;

            annotation { "Name" : "Merge sacrificial bridge into part", "Default" : true }
            definition.mergeBridgeIntoPart is boolean;
        }
        else
        {
            annotation { "Name" : "Side wall faces to brace", "Filter" : EntityType.FACE }
            definition.finWallFaces is Query;

            annotation { "Name" : "Optional contact point(s) on wall", "Filter" : EntityType.VERTEX || BodyType.MATE_CONNECTOR }
            definition.finAnchor is Query;

            annotation { "Name" : "Flip outward direction", "Default" : false }
            definition.finFlipOutward is boolean;

            annotation { "Name" : "Base reach on bed" }
            isLength(definition.finReach, FIN_REACH_BOUNDS);

            annotation { "Name" : "Fin thickness (x line width)" }
            isInteger(definition.finLineMultiple, FIN_THICK_MULT_BOUNDS);

            annotation { "Name" : "Tear-tab Z spacing" }
            isLength(definition.finTabPitch, FIN_TAB_PITCH_BOUNDS);
        }

        if (definition.supportMode == SupportMode.SMART_DRUM || definition.supportMode == SupportMode.ANTI_WOBBLE_FIN)
        {
            annotation { "Name" : "XY clearance from vertical walls" }
            isLength(definition.xyClearance, XY_CLEARANCE_BOUNDS);

            annotation { "Name" : "Enable 2-layer base flange", "Default" : true }
            definition.enableBaseFlange is boolean;
            if (definition.enableBaseFlange)
            {
                if (definition.supportMode == SupportMode.SMART_DRUM)
                {
                    annotation { "Name" : "Base flange direction", "Default" : FlangeDirection.OUTWARD }
                    definition.flangeDirection is FlangeDirection;
                }
                annotation { "Name" : "Base flange width" }
                isLength(definition.flangeWidth, FLANGE_W_BOUNDS);
            }
        }

        if (definition.supportMode == SupportMode.SMART_DRUM)
        {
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

            annotation { "Name" : "Enable vertical collapse C-slit", "Default" : false }
            definition.enableCollapseSlit is boolean;
            if (definition.enableCollapseSlit)
            {
                annotation { "Name" : "C-slit width" }
                isLength(definition.slitWidth, SLIT_W_BOUNDS);

                annotation { "Name" : "Optional slit location (vertex or mate connector)", "Filter" : EntityType.VERTEX || BodyType.MATE_CONNECTOR, "MaxNumberOfPicks" : 1 }
                definition.slitLocation is Query;
            }

            annotation { "Name" : "Enable self-supporting plier pull-tab", "Default" : false }
            definition.enablePullTab is boolean;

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
        }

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

        // Snapshot non-support solid bodies BEFORE creating any new geometry
        var existingNonSupports = collectNonSupportBodies(context);

        if (definition.supportMode == SupportMode.SMART_DRUM)
        {
            buildSmartDrum(context, id, definition, bedCS, existingNonSupports);
        }
        else if (definition.supportMode == SupportMode.SACRIFICIAL_BRIDGE)
        {
            buildSacrificialBridge(context, id, definition, bedCS);
        }
        else
        {
            buildAntiWobbleFin(context, id, definition, bedCS, existingNonSupports);
        }
    });


// =============================================================================
// SHARED GEOMETRY & LAYER-GRID HELPERS
// =============================================================================

function collectNonSupportBodies(context is Context) returns array
{
    var allSolids = evaluateQuery(context, qAllModifiableSolidBodies());
    var out = [];
    for (var b in allSolids)
    {
        var roleAttrs = getAttributes(context, {
            "entities" : b,
            "name" : "orca_support_role"
        });
        if (size(roleAttrs) == 0)
        {
            out = append(out, b);
        }
    }
    return out;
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
    var tol = 1e-4 * millimeter;
    var pts = sort(rawPts, function(a, b)
    {
        if (a[0] < b[0] - tol)
        {
            return -1;
        }
        if (a[0] > b[0] + tol)
        {
            return 1;
        }
        if (a[1] < b[1] - tol)
        {
            return -1;
        }
        if (a[1] > b[1] + tol)
        {
            return 1;
        }
        return 0;
    });

    // Deduplicate near-identical points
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

        try silent
        {
            var skId = id + ("padSk_" ~ fIdx);
            var sk = newSketchOnPlane(context, skId, { "sketchPlane" : bedPlane });
            skPolyline(sk, "padPoly", { "points" : offsetPts });
            skSolve(sk);
            var extId = id + ("padExt_" ~ fIdx);
            opExtrude(context, extId, {
                "entities" : qSketchRegion(skId),
                "direction" : bedCS.zAxis,
                "endBound" : BoundingType.BLIND,
                "endDepth" : padH
            });
            opDeleteBodies(context, id + ("padSkDel_" ~ fIdx), {
                "entities" : qCreatedBy(skId, EntityType.BODY)
            });
            created = append(created, qCreatedBy(extId, EntityType.BODY));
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

function buildSmartDrum(context is Context, id is Id, definition is map, bedCS is CoordSystem, existingNonSupports is array)
{
    var selectedFaces = evaluateQuery(context, definition.overhangFaces);
    if (size(selectedFaces) == 0)
    {
        throw regenError("Select at least one planar downward-facing overhang face.", ["overhangFaces"]);
    }

    var lh = definition.layerHeight;
    var flh = definition.firstLayerHeight;
    var lw = definition.lineWidth;

    // 1. Validate planar -Z overhang faces and group coplanar faces by Z height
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
        validItems = append(validItems, {
            "face" : f,
            "owner" : qOwnerBody(f),
            "zOverhang" : zOver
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

    // Group coplanar overhang faces if autoMergeCoplanar is enabled
    var groups = [];
    if (definition.autoMergeCoplanar)
    {
        for (var item in validItems)
        {
            var placed = false;
            for (var g = 0; g < size(groups); g += 1)
            {
                if (abs(groups[g].zOverhang - item.zOverhang) < 0.01 * millimeter)
                {
                    groups[g].faces = append(groups[g].faces, item.face);
                    groups[g].owners = append(groups[g].owners, item.owner);
                    placed = true;
                    break;
                }
            }
            if (!placed)
            {
                groups = append(groups, {
                    "zOverhang" : item.zOverhang,
                    "faces" : [item.face],
                    "owners" : [item.owner]
                });
            }
        }
    }
    else
    {
        for (var item in validItems)
        {
            groups = append(groups, {
                "zOverhang" : item.zOverhang,
                "faces" : [item.face],
                "owners" : [item.owner]
            });
        }
    }

    var allNonSupportQ = (size(existingNonSupports) > 0) ? qUnion(existingNonSupports) : qNothing();
    var drumCounter = 0;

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
                try silent
                {
                    var hullBody = buildCoplanarHullBridge(context, gid + "hullBridge", grp.faces, bedCS, zOver);
                    if (!isQueryEmpty(context, hullBody))
                    {
                        opBoolean(context, gid + "hullUnion", {
                            "tools" : qUnion([prismQ, hullBody]),
                            "operationType" : BooleanOperationType.UNION
                        });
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

        // Edge-aware lateral offset: classify every vertical side face via point-in-parent probe
        var wallAdjFaces = [];
        var allSideFaces = evaluateQuery(context, qOwnedByBody(qUnion(activeSolids), EntityType.FACE));
        var uvSamples = [
            vector(0.25, 0.5),
            vector(0.50, 0.5),
            vector(0.75, 0.5),
            vector(0.50, 0.25),
            vector(0.50, 0.75)
        ];

        for (var sf in allSideFaces)
        {
            var sfp = evFaceTangentPlane(context, { "face" : sf, "parameter" : vector(0.5, 0.5) });
            if (abs(dot(sfp.normal, bedCS.zAxis)) > 0.1)
            {
                // Horizontal cap face (top or bottom), not a side wall
                continue;
            }
            var isWallAdj = false;
            for (var uv in uvSamples)
            {
                var pPlane = evFaceTangentPlane(context, { "face" : sf, "parameter" : uv });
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

        // STEP 3: Lower-Body Obstruction Trimming (with bottomZGapLayers + fallback + floating cleanup)
        var supportQ = qBodyType(prismQ, BodyType.SOLID);
        if (size(existingNonSupports) > 0 && !isQueryEmpty(context, supportQ))
        {
            var sBox = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : bedCS });
            var obsBottomGap = definition.bottomZGapLayers * lh;
            var obsXY = max(0 * millimeter, definition.xyClearance - 0.02 * millimeter);

            for (var bIdx = 0; bIdx < size(existingNonSupports); bIdx += 1)
            {
                var obsB = existingNonSupports[bIdx];
                var bBox = evBox3d(context, { "topology" : obsB, "tight" : true, "cSys" : bedCS });

                // Fast AABB rejection
                if (bBox.maxCorner[0] + obsXY < sBox.minCorner[0] ||
                    bBox.minCorner[0] - obsXY > sBox.maxCorner[0] ||
                    bBox.maxCorner[1] + obsXY < sBox.minCorner[1] ||
                    bBox.minCorner[1] - obsXY > sBox.maxCorner[1] ||
                    bBox.maxCorner[2] + obsBottomGap < sBox.minCorner[2] ||
                    bBox.minCorner[2] > sBox.maxCorner[2])
                {
                    continue;
                }

                // Always subtract exact obstructing body first (keepTools = true)
                try silent
                {
                    opBoolean(context, gid + ("obsExact_" ~ bIdx), {
                        "targets" : supportQ,
                        "tools" : obsB,
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : true
                    });
                }

                // Build clearance cutter (absolute-Z quantized upward shelf gap, lateral +obsXY)
                if (obsBottomGap > 1e-4 * millimeter || obsXY > 1e-4 * millimeter)
                {
                    var offsetWorked = false;
                    var copyId = gid + ("obsCopy_" ~ bIdx);
                    try silent
                    {
                        opPattern(context, copyId, {
                            "entities" : obsB,
                            "transforms" : [identityTransform()],
                            "instanceNames" : ["c_" ~ bIdx]
                        });
                        var cutterBody = qCreatedBy(copyId, EntityType.BODY);
                        var cFaces = evaluateQuery(context, qOwnedByBody(cutterBody, EntityType.FACE));
                        var horizUpGroups = [];
                        var slopedUpFaces = [];
                        var sideCFaces = [];

                        for (var cf in cFaces)
                        {
                            var cfp = evFaceTangentPlane(context, { "face" : cf, "parameter" : vector(0.5, 0.5) });
                            var dz = dot(cfp.normal, bedCS.zAxis);
                            if (dz > 0.99)
                            {
                                // Snap horizontal shelf upward gap to exact absolute layer grid
                                var zShelf = pointZInCS(cfp.origin, bedCS);
                                if (zShelf > 0.05 * millimeter && zShelf < zSupportTop)
                                {
                                    var nShelf = lastSlicedLayerBelow(zShelf, flh, lh);
                                    var zSupportBot = layerTopZ(nShelf + definition.bottomZGapLayers, flh, lh);
                                    var exactUp = max(0 * millimeter, zSupportBot - zShelf);
                                    if (exactUp > 1e-4 * millimeter)
                                    {
                                        var added = false;
                                        for (var hg = 0; hg < size(horizUpGroups); hg += 1)
                                        {
                                            if (abs(horizUpGroups[hg].offset - exactUp) < 0.005 * millimeter)
                                            {
                                                horizUpGroups[hg].faces = append(horizUpGroups[hg].faces, cf);
                                                added = true;
                                                break;
                                            }
                                        }
                                        if (!added)
                                        {
                                            horizUpGroups = append(horizUpGroups, {
                                                "offset" : exactUp,
                                                "faces" : [cf]
                                            });
                                        }
                                    }
                                }
                            }
                            else if (dz > 0.1)
                            {
                                slopedUpFaces = append(slopedUpFaces, cf);
                            }
                            else if (abs(dz) <= 0.1)
                            {
                                sideCFaces = append(sideCFaces, cf);
                            }
                        }

                        for (var hg = 0; hg < size(horizUpGroups); hg += 1)
                        {
                            opOffsetFace(context, gid + ("obsUpH_" ~ bIdx ~ "_" ~ hg), {
                                "moveFaces" : qUnion(horizUpGroups[hg].faces),
                                "offsetDistance" : horizUpGroups[hg].offset
                            });
                        }
                        if (size(slopedUpFaces) > 0 && obsBottomGap > 1e-4 * millimeter)
                        {
                            opOffsetFace(context, gid + ("obsUpS_" ~ bIdx), {
                                "moveFaces" : qUnion(slopedUpFaces),
                                "offsetDistance" : obsBottomGap
                            });
                        }
                        if (size(sideCFaces) > 0 && obsXY > 1e-4 * millimeter)
                        {
                            opOffsetFace(context, gid + ("obsSide_" ~ bIdx), {
                                "moveFaces" : qUnion(sideCFaces),
                                "offsetDistance" : obsXY
                            });
                        }
                        opBoolean(context, gid + ("obsSubOff_" ~ bIdx), {
                            "targets" : supportQ,
                            "tools" : cutterBody,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                        offsetWorked = true;
                    }
                    if (!offsetWorked)
                    {
                        // Clean up failed offset copy if it still exists
                        try silent
                        {
                            opDeleteBodies(context, gid + ("obsDelFail_" ~ bIdx), {
                                "entities" : qCreatedBy(copyId, EntityType.BODY)
                            });
                        }
                        // Guaranteed Parasolid fallback: shifted-body clearance array (quantized upward shift)
                        var fbUpShift = obsBottomGap;
                        if (bBox.maxCorner[2] > 0.05 * millimeter && bBox.maxCorner[2] < zSupportTop)
                        {
                            var nTopObs = lastSlicedLayerBelow(bBox.maxCorner[2], flh, lh);
                            var zBotQuant = layerTopZ(nTopObs + definition.bottomZGapLayers, flh, lh);
                            fbUpShift = max(obsBottomGap, zBotQuant - bBox.maxCorner[2]);
                        }
                        var xforms = [];
                        var names = [];
                        if (fbUpShift > 1e-4 * millimeter)
                        {
                            xforms = append(xforms, transform(bedCS.zAxis * fbUpShift));
                            names = append(names, "up");
                        }
                        if (obsXY > 1e-4 * millimeter)
                        {
                            xforms = append(xforms, transform(bedCS.xAxis * obsXY));
                            names = append(names, "px");
                            xforms = append(xforms, transform(-bedCS.xAxis * obsXY));
                            names = append(names, "nx");
                            xforms = append(xforms, transform(yAxis(bedCS) * obsXY));
                            names = append(names, "py");
                            xforms = append(xforms, transform(-yAxis(bedCS) * obsXY));
                            names = append(names, "ny");
                        }
                        if (size(xforms) > 0)
                        {
                            try silent
                            {
                                var fbId = gid + ("obsFb_" ~ bIdx);
                                opPattern(context, fbId, {
                                    "entities" : obsB,
                                    "transforms" : xforms,
                                    "instanceNames" : names
                                });
                                opBoolean(context, gid + ("obsSubFb_" ~ bIdx), {
                                    "targets" : supportQ,
                                    "tools" : qCreatedBy(fbId, EntityType.BODY),
                                    "operationType" : BooleanOperationType.SUBTRACTION,
                                    "keepTools" : false
                                });
                            }
                        }
                    }
                }
            }

            // Delete disconnected fragments that no longer touch zSupportTop
            var frags = evaluateQuery(context, qBodyType(prismQ, BodyType.SOLID));
            for (var fI = 0; fI < size(frags); fI += 1)
            {
                var fbb = evBox3d(context, { "topology" : frags[fI], "tight" : true, "cSys" : bedCS });
                if (fbb.maxCorner[2] < zSupportTop - 0.5 * lh)
                {
                    try silent
                    {
                        opDeleteBodies(context, gid + ("delFrag_" ~ fI), {
                            "entities" : frags[fI]
                        });
                    }
                }
            }
        }

        supportQ = qBodyType(prismQ, BodyType.SOLID);
        if (isQueryEmpty(context, supportQ))
        {
            reportFeatureWarning(context, id, "Support body was completely removed by clearance/obstruction trimming.");
            continue;
        }

        // STEP 3A: Apply +freeEdgeOffset AFTER obstruction trimming so it stays strictly above the support's bottom face and never wraps down around the part
        if (abs(definition.freeEdgeOffset) > 1e-4 * millimeter)
        {
            var postSideFaces = evaluateQuery(context, qOwnedByBody(supportQ, EntityType.FACE));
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
                for (var uv in uvSamples)
                {
                    var sampleP = evFaceTangentPlane(context, { "face" : psf, "parameter" : uv });
                    var nH = sampleP.normal - bedCS.zAxis * dot(sampleP.normal, bedCS.zAxis);
                    if (norm(nH) < 1e-4)
                    {
                        continue;
                    }
                    var nOut = normalize(nH);
                    var probeDist = max(0.08 * millimeter, definition.xyClearance + 0.1 * millimeter);
                    var pTopEdge = sampleP.origin + bedCS.zAxis * (zOver - pointZInCS(sampleP.origin, bedCS));
                    var pBotEdge = sampleP.origin + bedCS.zAxis * ((psBox.minCorner[2] + 0.15 * millimeter) - pointZInCS(sampleP.origin, bedCS));
                    var prTop1 = pTopEdge - bedCS.zAxis * (0.05 * millimeter) + nOut * (0.05 * millimeter);
                    var prTop2 = pTopEdge - bedCS.zAxis * (0.35 * millimeter) + nOut * probeDist;
                    var prMid = sampleP.origin + nOut * probeDist;
                    var prBot = pBotEdge + nOut * probeDist;
                    if (!isQueryEmpty(context, qContainsPoint(allNonSupportQ, prTop1)) ||
                        !isQueryEmpty(context, qContainsPoint(allNonSupportQ, prTop2)) ||
                        !isQueryEmpty(context, qContainsPoint(allNonSupportQ, prMid)) ||
                        !isQueryEmpty(context, qContainsPoint(allNonSupportQ, prBot)))
                    {
                        blockedOut = true;
                        break;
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
                if (definition.freeEdgeOffset > 0 * millimeter && !isQueryEmpty(context, allNonSupportQ))
                {
                    try silent
                    {
                        opBoolean(context, gid + "freeTrimObs", {
                            "targets" : supportQ,
                            "tools" : allNonSupportQ,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }
                }
            }
        }

        supportQ = qBodyType(prismQ, BodyType.SOLID);
        if (isQueryEmpty(context, supportQ))
        {
            continue;
        }

        // STEP 3B: Conformal companion support_blocker (exact shape of support drum, lifted into overhang face)
        if (definition.generateSupportBlocker)
        {
            var blkCopyId = gid + "blkCopy";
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
                            var blkExtId = gid + "blkLiftExt";
                            opExtrude(context, blkExtId, {
                                "entities" : qUnion(blkTopFaces),
                                "direction" : bedCS.zAxis,
                                "endBound" : BoundingType.BLIND,
                                "endDepth" : liftDist
                            });
                            opBoolean(context, gid + "blkLiftUnion", {
                                "tools" : qUnion([blkQ, qCreatedBy(blkExtId, EntityType.BODY)]),
                                "operationType" : BooleanOperationType.UNION
                            });
                        }
                    }
                }
                var blkSolids = evaluateQuery(context, qBodyType(blkQ, BodyType.SOLID));
                for (var bsIdx = 0; bsIdx < size(blkSolids); bsIdx += 1)
                {
                    tagSupportBody(
                        context,
                        blkSolids[bsIdx],
                        "blocker",
                        {
                            "subtype" : "support_blocker",
                            "orca_support_role" : "blocker"
                        },
                        "SUP_Blocker_" ~ (drumCounter + bsIdx + 1),
                        color(0.0, 0.8, 1.0, 0.15)
                    );
                }
            }
        }

        // STEP 4: Slatted Top Contact Layer (configurable railLayers, single sketch + single subtraction)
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
                    try silent
                    {
                        opBoolean(context, gid + "slatSub", {
                            "targets" : supportQ,
                            "tools" : qCreatedBy(slExtId, EntityType.BODY),
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                }
            }
        }

        // STEP 5A: Pick best free-edge vertical wall on drum for C-slit and/or Plier Pull-Tab
        var flangeH = flh + lh;
        var minWallH = flangeH;
        supportQ = qBodyType(prismQ, BodyType.SOLID);
        var chosenWall = pickBestFreeVerticalWall(context, supportQ, bedCS, allNonSupportQ, minWallH);

        // STEP 5B: 2-Layer Base Flange at drum bottom (works on Z = 0 build plate AND elevated horizontal shelves)
        var extraFlangeBodies = [];
        if (definition.enableBaseFlange)
        {
            var flBodies = evaluateQuery(context, supportQ);
            var wantOut = (definition.flangeDirection == FlangeDirection.OUTWARD || definition.flangeDirection == FlangeDirection.BOTH);
            var wantIn = (definition.flangeDirection == FlangeDirection.INWARD || definition.flangeDirection == FlangeDirection.BOTH);
            var flObsXY = max(0 * millimeter, definition.xyClearance - 0.02 * millimeter);

            for (var flIdx = 0; flIdx < size(flBodies); flIdx += 1)
            {
                var fb = flBodies[flIdx];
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
                        var padSideFaces = [];
                        for (var pf in evaluateQuery(context, qOwnedByBody(padQ, EntityType.FACE)))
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

                    // Trim outward flange cleanly away from parent/obstructing walls overlapping [zBot, zBot + botFlangeH]
                    if (!isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)) && size(existingNonSupports) > 0)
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
                        if (flObsXY > 1e-4 * millimeter && !isQueryEmpty(context, qBodyType(padQ, BodyType.SOLID)))
                        {
                            var pBox = evBox3d(context, { "topology" : qBodyType(padQ, BodyType.SOLID), "tight" : true, "cSys" : bedCS });
                            for (var obI = 0; obI < size(existingNonSupports); obI += 1)
                            {
                                var obB = existingNonSupports[obI];
                                var obBox = evBox3d(context, { "topology" : obB, "tight" : true, "cSys" : bedCS });
                                if (obBox.minCorner[2] > zBot + botFlangeH + 0.1 * millimeter ||
                                    obBox.maxCorner[2] < zBot - 0.05 * millimeter ||
                                    obBox.maxCorner[0] + flObsXY < pBox.minCorner[0] ||
                                    obBox.minCorner[0] - flObsXY > pBox.maxCorner[0] ||
                                    obBox.maxCorner[1] + flObsXY < pBox.minCorner[1] ||
                                    obBox.minCorner[1] - flObsXY > pBox.maxCorner[1])
                                {
                                    continue;
                                }
                                try silent
                                {
                                    var cPatId = fid + ("flClr_" ~ obI);
                                    opPattern(context, cPatId, {
                                        "entities" : obB,
                                        "transforms" : [
                                            transform(bedCS.xAxis * flObsXY),
                                            transform(-bedCS.xAxis * flObsXY),
                                            transform(yAxis(bedCS) * flObsXY),
                                            transform(-yAxis(bedCS) * flObsXY)
                                        ],
                                        "instanceNames" : ["px", "nx", "py", "ny"]
                                    });
                                    opBoolean(context, fid + ("flClrSub_" ~ obI), {
                                        "targets" : qBodyType(padQ, BodyType.SOLID),
                                        "tools" : qCreatedBy(cPatId, EntityType.BODY),
                                        "operationType" : BooleanOperationType.SUBTRACTION,
                                        "keepTools" : false
                                    });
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
                    // OUTWARD only: union directly into drum body (top face at zBot+botFlangeH slices solid via top_shell_layers while center stays hollow!)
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
                        // If coplanar union ever fails, trim bottom botFlangeH off drum and keep flange as non-overlapping solid base
                        try silent
                        {
                            var trimBotCut = createBoxInCS(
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
                        }
                        extraFlangeBodies = append(extraFlangeBodies, padQ);
                    }
                }
                else
                {
                    // INWARD or BOTH: carve hollow center inset by flangeWidth, trim bottom botFlangeH off drum (zero overlap), tag solid 2-layer ring
                    var holeId = fid + "holeExt";
                    try silent
                    {
                        opExtrude(context, holeId, {
                            "entities" : qUnion(botFaces),
                            "direction" : bedCS.zAxis,
                            "endBound" : BoundingType.BLIND,
                            "endDepth" : botFlangeH + 0.5 * millimeter
                        });
                        var holeQ = qCreatedBy(holeId, EntityType.BODY);
                        var hSideFaces = [];
                        for (var hf in evaluateQuery(context, qOwnedByBody(holeQ, EntityType.FACE)))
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
                                if ((hBox.maxCorner[0] - hBox.minCorner[0]) < origSpanX - 0.2 * millimeter ||
                                    (hBox.maxCorner[1] - hBox.minCorner[1]) < origSpanY - 0.2 * millimeter)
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
                                    if ((hBox2.maxCorner[0] - hBox2.minCorner[0]) < origSpanX - 0.2 * millimeter ||
                                        (hBox2.maxCorner[1] - hBox2.minCorner[1]) < origSpanY - 0.2 * millimeter)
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
                        else if (!isQueryEmpty(context, holeQ))
                        {
                            opDeleteBodies(context, fid + "holeDel", { "entities" : holeQ });
                        }
                    }

                    // Trim bottom botFlangeH off drum so drum rests flush on top of SUP_Flange with zero overlap
                    try silent
                    {
                        var drumBotCut = createBoxInCS(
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
                    }
                    extraFlangeBodies = append(extraFlangeBodies, padQ);
                }
            }
        }

        supportQ = qBodyType(prismQ, BodyType.SOLID);

        // STEP 5C: Vertical Collapse C-Slit (stops above base flange and below solid cap)
        if (definition.enableCollapseSlit)
        {
            var capStopLayers = max(definition.solidCapLayers, definition.enableSlattedTop ? (definition.railLayers + 1) : 0);
            var zSlitTop = zSupportTop - capStopLayers * lh;
            var drumMinZ = evBox3d(context, { "topology" : supportQ, "tight" : true, "cSys" : bedCS }).minCorner[2];
            var slitFlangeH = (abs(drumMinZ) < 0.05 * millimeter) ? (flh + lh) : (2 * lh);
            var zSlitBot = definition.enableBaseFlange ? (drumMinZ + slitFlangeH) : (drumMinZ - 0.5 * millimeter);
            if (zSlitTop <= zSlitBot + lh)
            {
                reportFeatureWarning(context, id, "Support drum is too short for a collapse C-slit below the solid cap.");
            }
            else
            {
                var slitFaceInfo = chosenWall;
                if (!isQueryEmpty(context, definition.slitLocation))
                {
                    var locPt = evaluatePointQuery(context, definition.slitLocation);
                    if (locPt != undefined)
                    {
                        var nearWall = findNearestVerticalWall(context, supportQ, bedCS, locPt, minWallH);
                        if (nearWall != undefined)
                        {
                            slitFaceInfo = nearWall;
                        }
                    }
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
                    var slitCutter = createBoxInCS(
                        context,
                        gid + "slitCut",
                        slitCS,
                        vector(-cutIn, -halfW, zSlitBot),
                        vector(cutOut, halfW, zSlitTop)
                    );
                    try silent
                    {
                        opBoolean(context, gid + "slitSub", {
                            "targets" : supportQ,
                            "tools" : slitCutter,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                }
            }
        }

        // STEP 5D: Self-Supporting Plier Pull-Tab (45-deg chamfered underside so it prints cleanly)
        if (definition.enablePullTab && chosenWall != undefined)
        {
            var tabH = max(2.2 * millimeter, 6 * lh);
            var tabLen = 5.0 * millimeter;
            var tabW = 6.0 * millimeter;
            var zTabMax = zSupportTop - definition.solidCapLayers * lh - 1.0 * millimeter;
            var zTabBot = max(minWallH + 1.0 * millimeter, min(zTabMax - tabH - tabLen, zSupportTop * 0.35));
            if (zTabBot + tabH + tabLen <= zSupportTop - lh)
            {
                var outDir = chosenWall.outDir;
                // Right-handed frame: cross(tabNormal, outDir) = +bedCS.zAxis so sketch Y points upward
                var tabNormal = normalize(cross(outDir, bedCS.zAxis));
                var shiftAlong = definition.enableCollapseSlit ? (definition.slitWidth / 2 + tabW / 2 + 1.5 * millimeter) : 0 * millimeter;
                var tabOrigin = chosenWall.point
                    - bedCS.zAxis * (pointZInCS(chosenWall.point, bedCS) - zTabBot)
                    + tabNormal * (shiftAlong - tabW / 2);

                var tabPlane = plane(tabOrigin, tabNormal, outDir);
                var tabSkId = gid + "tabSk";
                var tsk = newSketchOnPlane(context, tabSkId, {
                    "sketchPlane" : tabPlane
                });
                // 45-deg self-supporting triangular gusset underside + 5 mm plier grip block
                var pts = [
                    vector(-1.2 * millimeter, 0 * millimeter),
                    vector(0 * millimeter, 0 * millimeter),
                    vector(tabLen, tabLen),
                    vector(tabLen, tabLen + tabH),
                    vector(-1.2 * millimeter, tabLen + tabH),
                    vector(-1.2 * millimeter, 0 * millimeter)
                ];
                skPolyline(tsk, "tabPoly", { "points" : pts });
                skSolve(tsk);

                var tabExtId = gid + "tabExt";
                opExtrude(context, tabExtId, {
                    "entities" : qSketchRegion(tabSkId),
                    "direction" : tabNormal,
                    "endBound" : BoundingType.BLIND,
                    "endDepth" : tabW
                });
                opDeleteBodies(context, gid + "tabSkDel", {
                    "entities" : qCreatedBy(tabSkId, EntityType.BODY)
                });
                var tabBody = qCreatedBy(tabExtId, EntityType.BODY);
                if (!isQueryEmpty(context, allNonSupportQ))
                {
                    try silent
                    {
                        opBoolean(context, gid + "tabClear", {
                            "targets" : tabBody,
                            "tools" : allNonSupportQ,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }
                }
                try silent
                {
                    opBoolean(context, gid + "tabUnion", {
                        "tools" : qUnion([supportQ, tabBody]),
                        "operationType" : BooleanOperationType.UNION
                    });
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

        // STEP 5E: Optional Multi-Material Split Interface Cap (top 2 * layerHeight) & Orca Tagging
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

            // Debug highlight top contact rails in green
            var railTopFaces = findHorizontalFacesAtZ(context, bodyQ, bedCS, zSupportTop, true);
            if (size(railTopFaces) > 0)
            {
                addDebugEntities(context, qUnion(railTopFaces), DebugColor.GREEN);
            }

            // Split interface cap (top 2 layers) if enabled
            var zSplit = zSupportTop - 2 * lh;
            if (definition.splitInterfaceCap && zSplit > bodyBox.minCorner[2] + 2 * lh)
            {
                var capCopyId = gid + ("capCopy_" ~ fbIdx);
                opPattern(context, capCopyId, {
                    "entities" : bodyQ,
                    "transforms" : [identityTransform()],
                    "instanceNames" : ["cap_" ~ fbIdx]
                });
                var capQ = qCreatedBy(capCopyId, EntityType.BODY);

                // Trim lower part off capQ, trim upper part off bodyQ
                var lowCut = createBoxInCS(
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

                var hiCut = createBoxInCS(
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

                var capCfg = {
                    "subtype" : "normal_part",
                    "extruder" : toString(round(definition.interfaceExtruder)),
                    "wall_loops" : "1",
                    "bottom_shell_layers" : "0",
                    "top_shell_layers" : "2",
                    "sparse_infill_density" : "100%",
                    "enable_support" : "0",
                    "orca_support_role" : "interface_cap"
                };
                tagSupportBody(context, capQ, "interface_cap", capCfg, "SUP_Cap_" ~ drumCounter, capColor);
            }

            tagSupportBody(context, bodyQ, "smart_drum", drumCfg, "SUP_Drum_" ~ drumCounter, drumColor);
        }
    }
}


// =============================================================================
// MODE 2: SACRIFICIAL BRIDGE (1-Layer Counterbore / Floating Hole Plug)
// =============================================================================

function buildSacrificialBridge(context is Context, id is Id, definition is map, bedCS is CoordSystem)
{
    var edges = evaluateQuery(context, definition.bridgeEdges);
    if (size(edges) == 0)
    {
        throw regenError("Select one or more closed hole edges (e.g. a counterbore through-hole edge).", ["bridgeEdges"]);
    }

    var lh = definition.layerHeight;
    var bridgeColor = color(1.0, 0.55, 0.0, 0.45);
    var createdCount = 0;

    for (var i = 0; i < size(edges); i += 1)
    {
        var edge = edges[i];
        var owner = qOwnerBody(edge);
        var ebb = evBox3d(context, { "topology" : edge, "tight" : true, "cSys" : bedCS });

        if (ebb.maxCorner[2] - ebb.minCorner[2] > 0.05 * millimeter)
        {
            reportFeatureWarning(context, id, "Skipped non-horizontal edge #" ~ (i + 1) ~ " (must lie on a horizontal plane in bed frame).");
            continue;
        }

        var zPlane = (ebb.minCorner[2] + ebb.maxCorner[2]) / 2;
        var skId = id + ("brSk_" ~ i);
        var bPlane = plane(bedCS.origin + bedCS.zAxis * zPlane, bedCS.zAxis, bedCS.xAxis);
        var sk = newSketchOnPlane(context, skId, {
            "sketchPlane" : bPlane
        });

        var drewShape = false;
        try silent
        {
            var curveDef = evCurveDefinition(context, { "edge" : edge });
            if (curveDef is Circle)
            {
                var cLocal = worldToPlane(bPlane, curveDef.coordSystem.origin);
                skCircle(sk, "holeCirc", {
                    "center" : cLocal,
                    "radius" : curveDef.radius + 0.15 * millimeter
                });
                drewShape = true;
            }
        }
        if (!drewShape)
        {
            var cx = (ebb.minCorner[0] + ebb.maxCorner[0]) / 2;
            var cy = (ebb.minCorner[1] + ebb.maxCorner[1]) / 2;
            var rx = (ebb.maxCorner[0] - ebb.minCorner[0]) / 2;
            var ry = (ebb.maxCorner[1] - ebb.minCorner[1]) / 2;
            if (rx < 0.2 * millimeter || ry < 0.2 * millimeter)
            {
                skSolve(sk);
                opDeleteBodies(context, id + ("brSkEmpty_" ~ i), {
                    "entities" : qCreatedBy(skId, EntityType.BODY)
                });
                continue;
            }
            if (abs(rx - ry) < 0.05 * millimeter)
            {
                skCircle(sk, "fbCirc", {
                    "center" : vector(cx, cy),
                    "radius" : rx + 0.15 * millimeter
                });
            }
            else
            {
                skRectangle(sk, "fbRect", {
                    "firstCorner" : vector(ebb.minCorner[0] - 0.15 * millimeter, ebb.minCorner[1] - 0.15 * millimeter),
                    "secondCorner" : vector(ebb.maxCorner[0] + 0.15 * millimeter, ebb.maxCorner[1] + 0.15 * millimeter)
                });
            }
        }
        skSolve(sk);

        var regionQ = qSketchRegion(skId);
        if (isQueryEmpty(context, regionQ))
        {
            opDeleteBodies(context, id + ("brSkFail_" ~ i), {
                "entities" : qCreatedBy(skId, EntityType.BODY)
            });
            continue;
        }

        var extId = id + ("brExt_" ~ i);
        opExtrude(context, extId, {
            "entities" : regionQ,
            "direction" : bedCS.zAxis,
            "endBound" : BoundingType.BLIND,
            "endDepth" : lh
        });
        opDeleteBodies(context, id + ("brSkDel_" ~ i), {
            "entities" : qCreatedBy(skId, EntityType.BODY)
        });

        var plugBody = qCreatedBy(extId, EntityType.BODY);
        createdCount += 1;

        if (definition.mergeBridgeIntoPart && !isQueryEmpty(context, owner))
        {
            try silent
            {
                opBoolean(context, id + ("brUnion_" ~ i), {
                    "tools" : qUnion([owner, plugBody]),
                    "operationType" : BooleanOperationType.UNION
                });
            }
        }
        else
        {
            var bridgeCfg = {
                "subtype" : "normal_part",
                "wall_loops" : "1",
                "bottom_shell_layers" : "1",
                "top_shell_layers" : "1",
                "sparse_infill_density" : "100%",
                "enable_support" : "0",
                "orca_support_role" : "sacrificial_bridge"
            };
            tagSupportBody(context, plugBody, "sacrificial_bridge", bridgeCfg, "SUP_Bridge_" ~ createdCount, bridgeColor);
        }
    }

    if (createdCount == 0)
    {
        reportFeatureWarning(context, id, "No sacrificial bridge created. Pick a closed horizontal circular or rectangular hole edge.");
    }
}


// =============================================================================
// MODE 3: ANTI-WOBBLE FIN (Curved-Wall-Safe Side Stability Buttress)
// =============================================================================

function buildAntiWobbleFin(context is Context, id is Id, definition is map, bedCS is CoordSystem, existingNonSupports is array)
{
    var faces = evaluateQuery(context, definition.finWallFaces);
    if (size(faces) == 0)
    {
        throw regenError("Select one or more vertical or curved side wall faces to brace.", ["finWallFaces"]);
    }

    var lh = definition.layerHeight;
    var flh = definition.firstLayerHeight;
    var lw = definition.lineWidth;
    var finT = lw * definition.finLineMultiple;
    var finColor = color(1.0, 0.55, 0.0, 0.45);
    var anchorQueries = evaluateQuery(context, definition.finAnchor);
    var finCounter = 0;

    for (var i = 0; i < size(faces); i += 1)
    {
        var face = faces[i];
        var owner = qOwnerBody(face);
        var fbb = evBox3d(context, { "topology" : face, "tight" : true, "cSys" : bedCS });

        var zTop = fbb.maxCorner[2] - 1.5 * millimeter;
        if (zTop <= flh + lh * 2)
        {
            zTop = fbb.maxCorner[2];
        }
        if (zTop <= flh + lh * 2)
        {
            reportFeatureWarning(context, id, "Skipped side wall face #" ~ (i + 1) ~ " (too short for an anti-wobble fin).");
            continue;
        }

        // Analytical surface detection so cylindrical faces work cleanly at any angle or contact point
        var midPlane = evFaceTangentPlane(context, { "face" : face, "parameter" : vector(0.5, 0.5) });
        var surfDef = undefined;
        try silent
        {
            surfDef = evSurfaceDefinition(context, { "face" : face });
        }
        var isCyl = (surfDef != undefined && surfDef is Cylinder);
        var cylSign = 1;
        var cylRad = 10.0 * millimeter;
        if (isCyl)
        {
            cylRad = surfDef.radius;
            var cOrg = surfDef.coordSystem.origin;
            var cAxis = normalize(surfDef.coordSystem.zAxis);
            var midV = (midPlane.origin - cOrg) - cAxis * dot(midPlane.origin - cOrg, cAxis);
            if (norm(midV) > 1e-4 * millimeter)
            {
                cylSign = (dot(midPlane.normal, midV) >= 0) ? 1 : -1;
            }
        }

        // Build list of (contactPt, rawNormal) targets — 1 per anchor if provided, else 1 at face midpoint
        var targets = [];
        if (size(anchorQueries) > 0)
        {
            for (var aIdx = 0; aIdx < size(anchorQueries); aIdx += 1)
            {
                var aq = anchorQueries[aIdx];
                var pt = evaluatePointQuery(context, aq);
                if (pt == undefined)
                {
                    continue;
                }
                var mc = undefined;
                try silent
                {
                    mc = evMateConnector(context, { "mateConnector" : aq });
                }

                if (isCyl)
                {
                    var cOrg = surfDef.coordSystem.origin;
                    var cAxis = normalize(surfDef.coordSystem.zAxis);
                    var rel = pt - cOrg;
                    var axial = cAxis * dot(rel, cAxis);
                    var vRad = rel - axial;
                    var radDir = undefined;
                    if (norm(vRad) > 1e-4 * millimeter)
                    {
                        radDir = normalize(vRad);
                    }
                    else if (mc != undefined)
                    {
                        // Mate connector sits on the cylinder center axis — use its X axis as radial direction
                        var mcX = mc.xAxis - cAxis * dot(mc.xAxis, cAxis);
                        if (norm(mcX) > 1e-4)
                        {
                            radDir = normalize(mcX);
                        }
                    }
                    if (radDir == undefined)
                    {
                        var midV = (midPlane.origin - cOrg) - cAxis * dot(midPlane.origin - cOrg, cAxis);
                        radDir = (norm(midV) > 1e-4 * millimeter) ? normalize(midV) : bedCS.xAxis;
                    }
                    var onCylPt = cOrg + axial + radDir * cylRad;
                    targets = append(targets, {
                        "point" : onCylPt,
                        "normal" : radDir * cylSign
                    });
                }
                else
                {
                    var hitPt = midPlane.origin;
                    var hitNorm = midPlane.normal;
                    try silent
                    {
                        var dRes = evDistance(context, { "side0" : pt, "side1" : face });
                        hitPt = dRes.sides[1].point;
                        if (dRes.sides[1].parameter is Vector)
                        {
                            var tp = evFaceTangentPlane(context, { "face" : face, "parameter" : dRes.sides[1].parameter });
                            hitPt = tp.origin;
                            hitNorm = tp.normal;
                        }
                    }
                    targets = append(targets, {
                        "point" : hitPt,
                        "normal" : hitNorm
                    });
                }
            }
        }
        else
        {
            var defPt = midPlane.origin;
            var defNorm = midPlane.normal;
            // Handle horizontal cylinder whose UV midpoint normal points straight +Z / -Z
            if (isCyl)
            {
                var nTest = defNorm - bedCS.zAxis * dot(defNorm, bedCS.zAxis);
                if (norm(nTest) < 0.15)
                {
                    var cOrg = surfDef.coordSystem.origin;
                    var cAxis = normalize(surfDef.coordSystem.zAxis);
                    var perpXY = cross(cAxis, bedCS.zAxis);
                    if (norm(perpXY) > 1e-4)
                    {
                        var radDir = normalize(perpXY);
                        var axial = cAxis * dot(midPlane.origin - cOrg, cAxis);
                        defPt = cOrg + axial + radDir * cylRad;
                        defNorm = radDir * cylSign;
                    }
                }
            }
            targets = append(targets, {
                "point" : defPt,
                "normal" : defNorm
            });
        }

        for (var tIdx = 0; tIdx < size(targets); tIdx += 1)
        {
            var tid = id + ("fin_" ~ i ~ "_" ~ tIdx);
            var tgt = targets[tIdx];
            var nHoriz = tgt.normal - bedCS.zAxis * dot(tgt.normal, bedCS.zAxis);
            if (norm(nHoriz) < 1e-4)
            {
                reportFeatureWarning(context, id, "Skipped contact target with purely vertical normal.");
                continue;
            }
            var outDir = normalize(nHoriz);
            if (definition.finFlipOutward)
            {
                outDir = -outDir;
            }
            // Right-handed frame where local X = outDir, local Y = +bedCS.zAxis, normal = cross(outDir, +Z)
            var sideDir = normalize(cross(outDir, bedCS.zAxis));

            var reach = definition.finReach;
            var xyGap = definition.xyClearance;
            var basePt = tgt.point - bedCS.zAxis * pointZInCS(tgt.point, bedCS);
            var finPlane = plane(basePt - sideDir * (finT / 2), sideDir, outDir);

            // Shallow inward reach so we conform cleanly to curved walls without stabbing through cylinders/pipes
            var inwardReach = isCyl ? max(1.2 * millimeter, min(3.5 * millimeter, cylRad * 0.45)) : 3.5 * millimeter;
            var tipDepth = max(2.0 * millimeter, finT * 2);
            var footLip = min(1.6 * millimeter, zTop * 0.25);

            var skId = tid + "sk";
            var sk = newSketchOnPlane(context, skId, { "sketchPlane" : finPlane });
            var pts = [
                vector(-inwardReach, 0 * millimeter),
                vector(reach, 0 * millimeter),
                vector(reach, footLip),
                vector(xyGap + tipDepth, zTop),
                vector(-inwardReach, zTop),
                vector(-inwardReach, 0 * millimeter)
            ];
            skPolyline(sk, "finPoly", { "points" : pts });
            skSolve(sk);

            var extId = tid + "ext";
            opExtrude(context, extId, {
                "entities" : qSketchRegion(skId),
                "direction" : sideDir,
                "endBound" : BoundingType.BLIND,
                "endDepth" : finT
            });
            opDeleteBodies(context, tid + "skDel", {
                "entities" : qCreatedBy(skId, EntityType.BODY)
            });
            var finBody = qCreatedBy(extId, EntityType.BODY);

            // Conformally subtract owner + outward-shifted owner copy so fin hugs curved/cylindrical walls with exact xyGap
            if (!isQueryEmpty(context, owner))
            {
                try silent
                {
                    opBoolean(context, tid + "trim0", {
                        "targets" : finBody,
                        "tools" : owner,
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : true
                    });
                }
                if (xyGap > 1e-4 * millimeter)
                {
                    try silent
                    {
                        var gPatId = tid + "gapPat";
                        opPattern(context, gPatId, {
                            "entities" : owner,
                            "transforms" : [transform(outDir * xyGap)],
                            "instanceNames" : ["g"]
                        });
                        opBoolean(context, tid + "trimG", {
                            "targets" : finBody,
                            "tools" : qCreatedBy(gPatId, EntityType.BODY),
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                }

                // Discard only stray inward slivers behind the wall (safe even if a base collar trims outer reach)
                var finCS = coordSystem(basePt, outDir, bedCS.zAxis);
                var pieces = evaluateQuery(context, qBodyType(finBody, BodyType.SOLID));
                for (var pI = 0; pI < size(pieces); pI += 1)
                {
                    var pbb = evBox3d(context, { "topology" : pieces[pI], "tight" : true, "cSys" : finCS });
                    if (pbb.maxCorner[0] <= xyGap + 0.4 * millimeter)
                    {
                        try silent
                        {
                            opDeleteBodies(context, tid + ("delIn_" ~ pI), {
                                "entities" : pieces[pI]
                            });
                        }
                    }
                }
            }

            finBody = qBodyType(finBody, BodyType.SOLID);
            if (isQueryEmpty(context, finBody))
            {
                continue;
            }

            // Conformal snap-off micro tear-tabs spaced every finTabPitch in Z (always at least 1 near top)
            var tabH = max(0.40 * millimeter, 2 * lh);
            var tabZs = [];
            var zTab = definition.finTabPitch;
            while (zTab < zTop - 1.0 * millimeter && size(tabZs) < 25)
            {
                tabZs = append(tabZs, zTab);
                zTab += definition.finTabPitch;
            }
            if (size(tabZs) == 0 && zTop > flh + lh * 4)
            {
                tabZs = [zTop - max(1.5 * millimeter, 3 * lh)];
            }

            for (var tabIdx = 0; tabIdx < size(tabZs); tabIdx += 1)
            {
                try silent
                {
                    var tSkId = tid + ("tabSk_" ~ tabIdx);
                    var tsk = newSketchOnPlane(context, tSkId, { "sketchPlane" : finPlane });
                    skRectangle(tsk, "tRect", {
                        "firstCorner" : vector(-inwardReach, tabZs[tabIdx]),
                        "secondCorner" : vector(xyGap + tipDepth * 0.85, tabZs[tabIdx] + tabH)
                    });
                    skSolve(tsk);
                    var tExtId = tid + ("tabExt_" ~ tabIdx);
                    opExtrude(context, tExtId, {
                        "entities" : qSketchRegion(tSkId),
                        "direction" : sideDir,
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : finT
                    });
                    opDeleteBodies(context, tid + ("tabSkDel_" ~ tabIdx), {
                        "entities" : qCreatedBy(tSkId, EntityType.BODY)
                    });
                    var tabQ = qCreatedBy(tExtId, EntityType.BODY);
                    if (!isQueryEmpty(context, owner))
                    {
                        opBoolean(context, tid + ("tabSub_" ~ tabIdx), {
                            "targets" : tabQ,
                            "tools" : owner,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }
                    var tabPieces = evaluateQuery(context, qBodyType(tabQ, BodyType.SOLID));
                    for (var tpI = 0; tpI < size(tabPieces); tpI += 1)
                    {
                        var dTab = evDistance(context, { "side0" : tabPieces[tpI], "side1" : finBody }).distance;
                        if (dTab > 0.05 * millimeter)
                        {
                            opDeleteBodies(context, tid + ("tabDelFar_" ~ tabIdx ~ "_" ~ tpI), {
                                "entities" : tabPieces[tpI]
                            });
                        }
                    }
                    var goodTabs = qBodyType(tabQ, BodyType.SOLID);
                    if (!isQueryEmpty(context, goodTabs))
                    {
                        opBoolean(context, tid + ("tabUnion_" ~ tabIdx), {
                            "tools" : qUnion([finBody, goodTabs]),
                            "operationType" : BooleanOperationType.UNION
                        });
                    }
                }
            }

            // Optional 2-layer bed adhesion foot
            if (definition.enableBaseFlange)
            {
                var flangeH = flh + lh;
                var fSkId = tid + "footSk";
                var footPlane = plane(basePt, bedCS.zAxis, outDir);
                var fsk = newSketchOnPlane(context, fSkId, { "sketchPlane" : footPlane });
                var halfFoot = definition.flangeWidth + finT / 2;
                skRectangle(fsk, "footRect", {
                    "firstCorner" : vector(xyGap + 0.2 * millimeter, -halfFoot),
                    "secondCorner" : vector(reach, halfFoot)
                });
                skSolve(fsk);
                var fExtId = tid + "footExt";
                opExtrude(context, fExtId, {
                    "entities" : qSketchRegion(fSkId),
                    "direction" : bedCS.zAxis,
                    "endBound" : BoundingType.BLIND,
                    "endDepth" : flangeH
                });
                opDeleteBodies(context, tid + "footSkDel", {
                    "entities" : qCreatedBy(fSkId, EntityType.BODY)
                });
                var footQ = qCreatedBy(fExtId, EntityType.BODY);
                if (!isQueryEmpty(context, owner))
                {
                    try silent
                    {
                        opBoolean(context, tid + "footClear", {
                            "targets" : footQ,
                            "tools" : owner,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }
                }
                try silent
                {
                    opBoolean(context, tid + "footUnion", {
                        "tools" : qUnion([finBody, footQ]),
                        "operationType" : BooleanOperationType.UNION
                    });
                }
            }

            finCounter += 1;
            var finCfg = {
                "subtype" : "normal_part",
                "wall_loops" : toString(round(definition.finLineMultiple)),
                "bottom_shell_layers" : "2",
                "top_shell_layers" : "2",
                "sparse_infill_density" : "0%",
                "enable_support" : "0",
                "orca_support_role" : "anti_wobble_fin"
            };
            tagSupportBody(context, qBodyType(finBody, BodyType.SOLID), "anti_wobble_fin", finCfg, "SUP_Fin_" ~ finCounter, finColor);
        }
    }

    if (finCounter == 0)
    {
        reportFeatureWarning(context, id, "No anti-wobble fin could be generated. Check Flip outward direction or wall height.");
    }
}


// =============================================================================
// FACE & POINT QUERY HELPERS
// =============================================================================

function findHorizontalFacesAtZ(context is Context, bodiesQ is Query, bedCS is CoordSystem, targetZ is ValueWithUnits, upward is boolean) returns array
{
    var faces = evaluateQuery(context, qOwnedByBody(bodiesQ, EntityType.FACE));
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
    var faces = evaluateQuery(context, qOwnedByBody(bodiesQ, EntityType.FACE));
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
    var faces = evaluateQuery(context, qOwnedByBody(bodiesQ, EntityType.FACE));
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
