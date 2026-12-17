FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * AntiWobbleFin (v2.0 — Leak-Free, Drafted-Wall & Multi-Part-Safe Stability Buttress)
 *
 * Generates thin, self-supporting stability fins that stay strictly outside
 * planar, drafted, curved, and cylindrical walls (including thin hollow shells
 * with side windows), with exact XY clearance against all non-support bodies,
 * wall-verified snap-off micro tear-tabs, optional maximum height cap, and an
 * optional 2-layer bed adhesion flange.
 *
 * Automatically tags generated bodies with `orca_config` (including `orca_parent_id`
 * and `orca_support_role`) for OrcaSlicer.
 */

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

const FLANGE_W_BOUNDS = {
    (millimeter) : [0.8, 3.0, 20.0]
} as LengthBoundSpec;

const FIN_REACH_BOUNDS = {
    (millimeter) : [4.0, 15.0, 100.0]
} as LengthBoundSpec;

const FIN_MAX_H_BOUNDS = {
    (millimeter) : [5.0, 40.0, 500.0]
} as LengthBoundSpec;

const FIN_TAB_PITCH_BOUNDS = {
    (millimeter) : [5.0, 12.0, 50.0]
} as LengthBoundSpec;

const FIN_THICK_MULT_BOUNDS = {
    (unitless) : [1, 2, 4]
} as IntegerBoundSpec;

annotation { "Feature Type Name" : "Anti-Wobble Fin" }
export const antiWobbleFin = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Side wall faces to brace", "Filter" : EntityType.FACE }
        definition.finWallFaces is Query;

        annotation { "Name" : "Optional contact point(s) on wall", "Filter" : EntityType.VERTEX || BodyType.MATE_CONNECTOR }
        definition.finAnchor is Query;

        annotation { "Name" : "Flip outward direction", "Default" : false }
        definition.finFlipOutward is boolean;

        annotation { "Name" : "XY clearance from wall" }
        isLength(definition.xyClearance, XY_CLEARANCE_BOUNDS);

        annotation { "Name" : "Base reach on bed" }
        isLength(definition.finReach, FIN_REACH_BOUNDS);

        annotation { "Name" : "Limit maximum height", "Default" : false }
        definition.limitMaxHeight is boolean;
        if (definition.limitMaxHeight)
        {
            annotation { "Name" : "Maximum height" }
            isLength(definition.maxFinHeight, FIN_MAX_H_BOUNDS);
        }

        annotation { "Name" : "Fin thickness (x line width)" }
        isInteger(definition.finLineMultiple, FIN_THICK_MULT_BOUNDS);

        annotation { "Name" : "Tear-tab Z spacing" }
        isLength(definition.finTabPitch, FIN_TAB_PITCH_BOUNDS);

        annotation { "Name" : "Enable 2-layer base flange", "Default" : true }
        definition.enableBaseFlange is boolean;
        if (definition.enableBaseFlange)
        {
            annotation { "Name" : "Base flange width" }
            isLength(definition.flangeWidth, FLANGE_W_BOUNDS);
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

        buildAntiWobbleFin(context, id, definition, bedCS);
    });


function pointZInCS(pt is Vector, cs is CoordSystem) returns ValueWithUnits
{
    return dot(pt - cs.origin, cs.zAxis);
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

/**
 * Pattern a single shifted copy of `toolBody`, subtract it from `targetsQ`,
 * and unconditionally delete any leftover copy if subtraction fails or has no overlap.
 */
function subtractShiftedBody(context is Context, id is Id, targetsQ is Query, toolBody is Query, shiftVec is Vector)
{
    if (isQueryEmpty(context, targetsQ) || isQueryEmpty(context, toolBody))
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

/**
 * Compute wall-surface point & inward probe direction at height `zVal` in `bedCS`,
 * tracking drafted/angled face normals and projecting onto `face` when available so
 * drafted walls do not falsely fail the solid-wall check.
 */
function probeWallAtZ(
    context is Context,
    owner is Query,
    face is Query,
    refPt is Vector,
    basePt is Vector,
    bedCS is CoordSystem,
    outDir is Vector,
    wallNormal is Vector,
    flipOutward is boolean,
    zVal is ValueWithUnits
) returns map
{
    var zRef = pointZInCS(refPt, bedCS);
    var nUnit = normalize(wallNormal);
    var nDotOut = dot(nUnit, outDir);
    var nDotZ = dot(nUnit, bedCS.zAxis);
    var dx = 0 * millimeter;
    if (abs(nDotOut) > 0.15 && abs(nDotZ) > 1e-4)
    {
        dx = -(zVal - zRef) * (nDotZ / nDotOut);
    }

    var surfacePt = basePt + bedCS.zAxis * zVal + outDir * dx;
    var probeNormal = flipOutward ? -nUnit : nUnit;
    if (dot(probeNormal, outDir) < 0)
    {
        probeNormal = -probeNormal;
    }

    // Refine surface point on curved/drafted faces via evDistance when close
    if (!isQueryEmpty(context, face))
    {
        try silent
        {
            var dRes = evDistance(context, { "side0" : surfacePt, "side1" : face });
            if (dRes.distance < 3.0 * millimeter)
            {
                var hitPt = dRes.sides[1].point;
                if (abs(pointZInCS(hitPt, bedCS) - zVal) < 0.6 * millimeter)
                {
                    surfacePt = hitPt;
                    dx = dot(hitPt - basePt, outDir);
                    if (dRes.sides[1].parameter is Vector)
                    {
                        var tp = evFaceTangentPlane(context, { "face" : face, "parameter" : dRes.sides[1].parameter });
                        var tpN = normalize(tp.normal);
                        if (dot(tpN, outDir) < 0)
                        {
                            tpN = -tpN;
                        }
                        probeNormal = tpN;
                    }
                }
            }
        }
    }

    if (isQueryEmpty(context, owner))
    {
        return { "hasWall" : true, "wallX" : dx };
    }

    var probe1 = surfacePt - probeNormal * (0.20 * millimeter);
    if (!isQueryEmpty(context, qContainsPoint(owner, probe1)))
    {
        return { "hasWall" : true, "wallX" : dx };
    }
    var probe2 = surfacePt - probeNormal * (0.50 * millimeter);
    if (!isQueryEmpty(context, qContainsPoint(owner, probe2)))
    {
        return { "hasWall" : true, "wallX" : dx };
    }
    var probe3 = surfacePt - outDir * (0.35 * millimeter);
    if (!isQueryEmpty(context, qContainsPoint(owner, probe3)))
    {
        return { "hasWall" : true, "wallX" : dx };
    }
    return { "hasWall" : false, "wallX" : dx };
}

function buildAntiWobbleFin(context is Context, id is Id, definition is map, bedCS is CoordSystem)
{
    var faces = evaluateQuery(context, definition.finWallFaces);
    if (size(faces) == 0)
    {
        throw regenError("Select one or more vertical or curved side wall faces to brace.", ["finWallFaces"]);
    }

    // Snapshot all non-support solid bodies and cache their bboxes in bedCS once
    var allSolidsQ = qAllModifiableSolidBodies();
    var allNonSupportQ = qSubtraction(allSolidsQ, qHasAttribute(allSolidsQ, "orca_support_role"));
    var nonSupportBodies = evaluateQuery(context, allNonSupportQ);
    var nonSupportEntries = [];
    for (var b in nonSupportBodies)
    {
        nonSupportEntries = append(nonSupportEntries, {
            "body" : b,
            "bounds" : evBox3d(context, { "topology" : b, "tight" : true, "cSys" : bedCS })
        });
    }

    var lh = definition.layerHeight;
    var flh = definition.firstLayerHeight;
    var lw = definition.lineWidth;
    var finT = lw * definition.finLineMultiple;
    var finWallLoops = ceil(definition.finLineMultiple / 2);
    var finColor = color(1.0, 0.55, 0.0, 0.45);
    var anchorQueries = evaluateQuery(context, definition.finAnchor);
    var finCounter = 0;

    // Associate each anchor with its nearest wall face (eliminates M x N Cartesian explosion)
    var anchorsByFace = [];
    for (var i = 0; i < size(faces); i += 1)
    {
        anchorsByFace = append(anchorsByFace, []);
    }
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
            var bestFaceIdx = 0;
            var bestDist = 1e9 * millimeter;
            for (var fI = 0; fI < size(faces); fI += 1)
            {
                try silent
                {
                    var dRes = evDistance(context, { "side0" : pt, "side1" : faces[fI] });
                    if (dRes.distance < bestDist)
                    {
                        bestDist = dRes.distance;
                        bestFaceIdx = fI;
                    }
                }
            }
            anchorsByFace[bestFaceIdx] = append(anchorsByFace[bestFaceIdx], {
                "query" : aq,
                "point" : pt
            });
        }
    }

    for (var i = 0; i < size(faces); i += 1)
    {
        // When anchors are provided, only build fins on faces that own at least one anchor
        if (size(anchorQueries) > 0 && size(anchorsByFace[i]) == 0)
        {
            continue;
        }

        var face = faces[i];
        var owner = qOwnerBody(face);
        var ownerBodies = evaluateQuery(context, owner);
        var parentTid = "";
        if (size(ownerBodies) > 0)
        {
            var tids = transientQueriesToStrings([ownerBodies[0]]);
            if (size(tids) > 0)
            {
                parentTid = tids[0];
            }
        }

        var fbb = evBox3d(context, { "topology" : face, "tight" : true, "cSys" : bedCS });

        var zTop = fbb.maxCorner[2] - 1.5 * millimeter;
        if (zTop <= flh + lh * 2)
        {
            zTop = fbb.maxCorner[2];
        }
        if (definition.limitMaxHeight)
        {
            zTop = min(zTop, definition.maxFinHeight);
        }
        if (zTop <= flh + lh * 2)
        {
            reportFeatureWarning(context, id, "Skipped side wall face #" ~ (i + 1) ~ " (too short for an anti-wobble fin).");
            continue;
        }

        // Analytical surface detection so cylindrical & planar vertical walls never get penetrated
        var midPlane = evFaceTangentPlane(context, { "face" : face, "parameter" : vector(0.5, 0.5) });
        var surfDef = undefined;
        try silent
        {
            surfDef = evSurfaceDefinition(context, { "face" : face });
        }
        var isCyl = (surfDef != undefined && surfDef is Cylinder);
        var isVertPlane = (surfDef != undefined && surfDef is Plane && abs(dot(surfDef.normal, bedCS.zAxis)) < 0.01);
        var isVertCyl = false;
        var cylSign = 1;
        var cylRad = 10.0 * millimeter;
        if (isCyl)
        {
            cylRad = surfDef.radius;
            var cOrg = surfDef.coordSystem.origin;
            var cAxis = normalize(surfDef.coordSystem.zAxis);
            isVertCyl = (abs(dot(cAxis, bedCS.zAxis)) > 0.99);
            var midV = (midPlane.origin - cOrg) - cAxis * dot(midPlane.origin - cOrg, cAxis);
            if (norm(midV) > 1e-4 * millimeter)
            {
                cylSign = (dot(midPlane.normal, midV) >= 0) ? 1 : -1;
            }
        }

        // Build list of (point, normal, radDir) targets for this face
        var targets = [];
        var faceAnchors = anchorsByFace[i];
        if (size(faceAnchors) > 0)
        {
            for (var aIdx = 0; aIdx < size(faceAnchors); aIdx += 1)
            {
                var aq = faceAnchors[aIdx].query;
                var pt = faceAnchors[aIdx].point;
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
                        "normal" : radDir * cylSign,
                        "radDir" : radDir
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
                        "normal" : hitNorm,
                        "radDir" : undefined
                    });
                }
            }
        }
        else
        {
            var defPt = midPlane.origin;
            var defNorm = midPlane.normal;
            var defRad = undefined;
            if (isCyl)
            {
                var cOrg = surfDef.coordSystem.origin;
                var cAxis = normalize(surfDef.coordSystem.zAxis);
                var midV = (midPlane.origin - cOrg) - cAxis * dot(midPlane.origin - cOrg, cAxis);
                defRad = (norm(midV) > 1e-4 * millimeter) ? normalize(midV) : bedCS.xAxis;

                // Handle horizontal cylinder whose UV midpoint normal points straight +Z / -Z
                var nTest = defNorm - bedCS.zAxis * dot(defNorm, bedCS.zAxis);
                if (norm(nTest) < 0.15)
                {
                    var perpXY = cross(cAxis, bedCS.zAxis);
                    if (norm(perpXY) > 1e-4)
                    {
                        defRad = normalize(perpXY);
                        var axial = cAxis * dot(midPlane.origin - cOrg, cAxis);
                        defPt = cOrg + axial + defRad * cylRad;
                        defNorm = defRad * cylSign;
                    }
                }
                else if (isVertCyl && !isQueryEmpty(context, owner))
                {
                    // Avoid default azimuth landing inside a side window on a vertical cylindrical shell
                    var zCheck = max(flh + lh * 3, zTop * 0.5);
                    var candOut = definition.finFlipOutward ? -(defRad * cylSign) : (defRad * cylSign);
                    var candBase = defPt - bedCS.zAxis * pointZInCS(defPt, bedCS);
                    if (!probeWallAtZ(context, owner, face, defPt, candBase, bedCS, candOut, defNorm, definition.finFlipOutward, zCheck).hasWall)
                    {
                        for (var step = 0; step < 8; step += 1)
                        {
                            var ang = (step * 45) * degree;
                            var tryRad = normalize(cos(ang) * bedCS.xAxis + sin(ang) * yAxis(bedCS));
                            var tryPt = cOrg - bedCS.zAxis * pointZInCS(cOrg, bedCS) + tryRad * cylRad;
                            var tryOut = definition.finFlipOutward ? -(tryRad * cylSign) : (tryRad * cylSign);
                            var tryNorm = tryRad * cylSign;
                            if (probeWallAtZ(context, owner, face, tryPt, tryPt, bedCS, tryOut, tryNorm, definition.finFlipOutward, zCheck).hasWall)
                            {
                                defRad = tryRad;
                                defPt = tryPt;
                                defNorm = tryNorm;
                                break;
                            }
                        }
                    }
                }
            }
            targets = append(targets, {
                "point" : defPt,
                "normal" : defNorm,
                "radDir" : defRad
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

            var xyGap = definition.xyClearance;
            var basePt = tgt.point - bedCS.zAxis * pointZInCS(tgt.point, bedCS);
            var finPlane = plane(basePt - sideDir * (finT / 2), sideDir, outDir);

            // Compute exact chord sagitta for curved cylinder across fin thickness so fin stays strictly OUTSIDE shell/windows
            var chordSag = 0 * millimeter;
            var isConcaveSide = false;
            if (isVertCyl && cylRad > finT * 0.51)
            {
                var ratio = (finT / 2) / cylRad;
                chordSag = cylRad * (1 - sqrt(max(0, 1 - ratio * ratio)));
                if (tgt.radDir != undefined && dot(outDir, tgt.radDir) < 0)
                {
                    isConcaveSide = true;
                }
            }

            // On vertical cylinders and vertical planes, start fin body STRICTLY OUTSIDE wall (>= +xyGap)
            var isStrictVertical = (isVertCyl || isVertPlane);
            var finStartX = isStrictVertical ? (xyGap + (isConcaveSide ? chordSag : 0 * millimeter)) : -1.5 * millimeter;
            var tabInnerX = isStrictVertical
                ? -(isConcaveSide ? (0.15 * millimeter) : (chordSag + 0.15 * millimeter))
                : -1.5 * millimeter;

            var tipDepth = max(2.0 * millimeter, finT * 2);
            var reach = max(definition.finReach, max(xyGap, finStartX) + tipDepth + 1.0 * millimeter);
            var footLip = min(1.6 * millimeter, zTop * 0.25);

            var skId = tid + "sk";
            var sk = newSketchOnPlane(context, skId, { "sketchPlane" : finPlane });
            var pts = [
                vector(finStartX, 0 * millimeter),
                vector(reach, 0 * millimeter),
                vector(reach, footLip),
                vector(max(xyGap, finStartX) + tipDepth, zTop),
                vector(finStartX, zTop),
                vector(finStartX, 0 * millimeter)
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

            // Trim against ALL overlapping non-support solid bodies (exact + outward-shifted with guaranteed cleanup)
            var trimToolsQ = owner;
            if (size(nonSupportEntries) > 0 && !isQueryEmpty(context, finBody))
            {
                var finBB = evBox3d(context, { "topology" : finBody, "tight" : true, "cSys" : bedCS });
                var pad = xyGap + max(1.0 * millimeter, definition.enableBaseFlange ? definition.flangeWidth : 1.0 * millimeter);
                var overlappingBodies = [];
                for (var nsIdx = 0; nsIdx < size(nonSupportEntries); nsIdx += 1)
                {
                    var nb = nonSupportEntries[nsIdx].bounds;
                    if (nb.maxCorner[0] + pad < finBB.minCorner[0] ||
                        nb.minCorner[0] - pad > finBB.maxCorner[0] ||
                        nb.maxCorner[1] + pad < finBB.minCorner[1] ||
                        nb.minCorner[1] - pad > finBB.maxCorner[1] ||
                        nb.maxCorner[2] + 0.5 * millimeter < finBB.minCorner[2] ||
                        nb.minCorner[2] - 0.5 * millimeter > finBB.maxCorner[2])
                    {
                        continue;
                    }
                    overlappingBodies = append(overlappingBodies, nonSupportEntries[nsIdx].body);
                }
                if (size(overlappingBodies) > 0)
                {
                    trimToolsQ = qUnion(overlappingBodies);
                }

                for (var obIdx = 0; obIdx < size(overlappingBodies); obIdx += 1)
                {
                    if (isQueryEmpty(context, qBodyType(finBody, BodyType.SOLID)))
                    {
                        break;
                    }
                    try silent
                    {
                        opBoolean(context, tid + ("trim0_" ~ obIdx), {
                            "targets" : qBodyType(finBody, BodyType.SOLID),
                            "tools" : overlappingBodies[obIdx],
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }
                    if (xyGap > 1e-4 * millimeter && !isQueryEmpty(context, qBodyType(finBody, BodyType.SOLID)))
                    {
                        subtractShiftedBody(
                            context,
                            tid + ("trimG_" ~ obIdx),
                            qBodyType(finBody, BodyType.SOLID),
                            overlappingBodies[obIdx],
                            outDir * xyGap
                        );
                    }
                }

                // Discard stray inward slivers behind the wall AND floating upper fragments disconnected from the bed
                var finCS = coordSystem(basePt, outDir, bedCS.zAxis);
                var pieces = evaluateQuery(context, qBodyType(finBody, BodyType.SOLID));
                for (var pI = 0; pI < size(pieces); pI += 1)
                {
                    var pbb = evBox3d(context, { "topology" : pieces[pI], "tight" : true, "cSys" : finCS });
                    var isInwardSliver = (pbb.maxCorner[0] <= xyGap + 0.4 * millimeter);
                    var isFloatingUpper = (pbb.minCorner[2] > flh + lh);
                    if (isInwardSliver || isFloatingUpper)
                    {
                        try silent
                        {
                            opDeleteBodies(context, tid + ("delFrag_" ~ pI), {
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

            // Conformal snap-off micro tear-tabs spaced every finTabPitch in Z (verified against drafted/vertical solid wall)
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

            var nudgeOffsets = [0 * millimeter, 1.5 * millimeter, -1.5 * millimeter, 3.0 * millimeter, -3.0 * millimeter];
            var tabsPlaced = 0;

            for (var tabIdx = 0; tabIdx < size(tabZs); tabIdx += 1)
            {
                var validZ = undefined;
                var validWallX = 0 * millimeter;
                for (var nOff in nudgeOffsets)
                {
                    var candZ = tabZs[tabIdx] + nOff;
                    if (candZ < flh + lh * 2 || candZ + tabH > zTop - 0.3 * millimeter)
                    {
                        continue;
                    }
                    var probeRes = probeWallAtZ(
                        context,
                        owner,
                        face,
                        tgt.point,
                        basePt,
                        bedCS,
                        outDir,
                        tgt.normal,
                        definition.finFlipOutward,
                        candZ + tabH / 2
                    );
                    if (probeRes.hasWall)
                    {
                        validZ = candZ;
                        validWallX = probeRes.wallX;
                        break;
                    }
                }
                if (validZ == undefined)
                {
                    // Window opening at this Z height — skip tear-tab so nothing protrudes into the shell
                    continue;
                }

                var tSkId = tid + ("tabSk_" ~ tabIdx);
                var tExtId = tid + ("tabExt_" ~ tabIdx);
                var tabMerged = false;
                var xInner = isStrictVertical ? tabInnerX : min(tabInnerX, validWallX - 0.6 * millimeter);
                var xOuter = max(max(xyGap, finStartX) + tipDepth * 0.85, validWallX + xyGap + tipDepth * 0.65);

                try silent
                {
                    var tsk = newSketchOnPlane(context, tSkId, { "sketchPlane" : finPlane });
                    skRectangle(tsk, "tRect", {
                        "firstCorner" : vector(xInner, validZ),
                        "secondCorner" : vector(xOuter, validZ + tabH)
                    });
                    skSolve(tsk);
                    opExtrude(context, tExtId, {
                        "entities" : qSketchRegion(tSkId),
                        "direction" : sideDir,
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : finT
                    });
                }
                if (!isQueryEmpty(context, qCreatedBy(tSkId, EntityType.BODY)))
                {
                    try silent
                    {
                        opDeleteBodies(context, tid + ("tabSkDel_" ~ tabIdx), {
                            "entities" : qCreatedBy(tSkId, EntityType.BODY)
                        });
                    }
                }

                var tabQ = qCreatedBy(tExtId, EntityType.BODY);
                if (!isQueryEmpty(context, tabQ))
                {
                    try silent
                    {
                        if (!isQueryEmpty(context, trimToolsQ))
                        {
                            opBoolean(context, tid + ("tabSub_" ~ tabIdx), {
                                "targets" : tabQ,
                                "tools" : trimToolsQ,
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
                            tabMerged = true;
                            tabsPlaced += 1;
                        }
                    }
                    // Guaranteed cleanup if boolean failed or tab did not merge into finBody
                    if (!tabMerged && !isQueryEmpty(context, qBodyType(tabQ, BodyType.SOLID)))
                    {
                        try silent
                        {
                            opDeleteBodies(context, tid + ("tabClean_" ~ tabIdx), {
                                "entities" : qBodyType(tabQ, BodyType.SOLID)
                            });
                        }
                    }
                }
            }

            if (tabsPlaced == 0)
            {
                reportFeatureWarning(context, id, "Fin #" ~ (finCounter + 1) ~ " aligned with a window opening (no tear-tabs attached). Pick a contact point on a solid wall pillar.");
            }

            // Optional 2-layer bed adhesion flange (strictly outside all non-support bodies, with guaranteed cleanup)
            if (definition.enableBaseFlange)
            {
                var flangeH = flh + lh;
                var fSkId = tid + "footSk";
                var fExtId = tid + "footExt";
                var footMerged = false;

                try silent
                {
                    var footPlane = plane(basePt, bedCS.zAxis, outDir);
                    var fsk = newSketchOnPlane(context, fSkId, { "sketchPlane" : footPlane });
                    var halfFoot = definition.flangeWidth + finT / 2;
                    var footStartX = max(xyGap, finStartX) + 0.1 * millimeter;
                    skRectangle(fsk, "footRect", {
                        "firstCorner" : vector(footStartX, -halfFoot),
                        "secondCorner" : vector(reach, halfFoot)
                    });
                    skSolve(fsk);
                    opExtrude(context, fExtId, {
                        "entities" : qSketchRegion(fSkId),
                        "direction" : bedCS.zAxis,
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : flangeH
                    });
                }
                if (!isQueryEmpty(context, qCreatedBy(fSkId, EntityType.BODY)))
                {
                    try silent
                    {
                        opDeleteBodies(context, tid + "footSkDel", {
                            "entities" : qCreatedBy(fSkId, EntityType.BODY)
                        });
                    }
                }

                var footQ = qCreatedBy(fExtId, EntityType.BODY);
                if (!isQueryEmpty(context, footQ))
                {
                    if (!isQueryEmpty(context, trimToolsQ))
                    {
                        try silent
                        {
                            opBoolean(context, tid + "footClear", {
                                "targets" : footQ,
                                "tools" : trimToolsQ,
                                "operationType" : BooleanOperationType.SUBTRACTION,
                                "keepTools" : true
                            });
                        }
                    }
                    var footSolids = evaluateQuery(context, qBodyType(footQ, BodyType.SOLID));
                    for (var fsI = 0; fsI < size(footSolids); fsI += 1)
                    {
                        try silent
                        {
                            var dFoot = evDistance(context, { "side0" : footSolids[fsI], "side1" : finBody }).distance;
                            if (dFoot > 0.05 * millimeter)
                            {
                                opDeleteBodies(context, tid + ("footDelFar_" ~ fsI), {
                                    "entities" : footSolids[fsI]
                                });
                            }
                        }
                    }
                    var goodFoot = qBodyType(footQ, BodyType.SOLID);
                    if (!isQueryEmpty(context, goodFoot))
                    {
                        try silent
                        {
                            opBoolean(context, tid + "footUnion", {
                                "tools" : qUnion([finBody, goodFoot]),
                                "operationType" : BooleanOperationType.UNION
                            });
                            footMerged = true;
                        }
                    }
                    if (!footMerged && !isQueryEmpty(context, qBodyType(footQ, BodyType.SOLID)))
                    {
                        try silent
                        {
                            opDeleteBodies(context, tid + "footClean", {
                                "entities" : qBodyType(footQ, BodyType.SOLID)
                            });
                        }
                    }
                }
            }

            finCounter += 1;
            var finCfg = {
                "subtype" : "normal_part",
                "wall_loops" : toString(finWallLoops),
                "bottom_shell_layers" : "2",
                "top_shell_layers" : "2",
                "sparse_infill_density" : "0%",
                "enable_support" : "0",
                "orca_support_role" : "anti_wobble_fin"
            };
            if (parentTid != "")
            {
                finCfg["orca_parent_id"] = parentTid;
            }
            tagSupportBody(context, qBodyType(finBody, BodyType.SOLID), "anti_wobble_fin", finCfg, "SUP_Fin_" ~ finCounter, finColor);
        }
    }

    if (finCounter == 0)
    {
        reportFeatureWarning(context, id, "No anti-wobble fin could be generated. Check Flip outward direction or wall height.");
    }
}
