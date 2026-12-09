FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * AntiWobbleFin (Curved-Wall & Windowed-Shell-Safe Side Stability Buttress)
 *
 * Generates thin, self-supporting stability fins that stay strictly outside
 * planar, curved, and cylindrical walls (including thin hollow shells with
 * side windows), with exact XY clearance, wall-verified snap-off micro tear-tabs,
 * optional maximum height cap, and an optional 2-layer bed adhesion flange.
 *
 * Automatically tags generated bodies with `orca_config` attributes for OrcaSlicer.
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

function hasSolidWallAtZ(context is Context, owner is Query, basePt is Vector, bedCS is CoordSystem, outDir is Vector, zVal is ValueWithUnits) returns boolean
{
    if (isQueryEmpty(context, owner))
    {
        return true;
    }
    var probe1 = basePt + bedCS.zAxis * zVal - outDir * (0.20 * millimeter);
    if (!isQueryEmpty(context, qContainsPoint(owner, probe1)))
    {
        return true;
    }
    var probe2 = basePt + bedCS.zAxis * zVal - outDir * (0.50 * millimeter);
    return !isQueryEmpty(context, qContainsPoint(owner, probe2));
}

function buildAntiWobbleFin(context is Context, id is Id, definition is map, bedCS is CoordSystem)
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

        // Build list of (point, normal, radDir) targets — 1 per anchor if provided, else 1 on solid wall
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
                    if (!hasSolidWallAtZ(context, owner, candBase, bedCS, candOut, zCheck))
                    {
                        for (var step = 0; step < 8; step += 1)
                        {
                            var ang = (step * 45) * degree;
                            var tryRad = normalize(cos(ang) * bedCS.xAxis + sin(ang) * yAxis(bedCS));
                            var tryPt = cOrg - bedCS.zAxis * pointZInCS(cOrg, bedCS) + tryRad * cylRad;
                            var tryOut = definition.finFlipOutward ? -(tryRad * cylSign) : (tryRad * cylSign);
                            if (hasSolidWallAtZ(context, owner, tryPt, bedCS, tryOut, zCheck))
                            {
                                defRad = tryRad;
                                defPt = tryPt;
                                defNorm = tryRad * cylSign;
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

            // On vertical cylinders and vertical planes, start fin body STRICTLY OUTSIDE wall (>= +xyGap) so it can NEVER penetrate a shell or window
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

            // Still trim against owner + outward-shifted owner copy so any protruding collars/bosses keep exact xyGap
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

                // Discard any stray inward slivers behind the wall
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

            // Conformal snap-off micro tear-tabs spaced every finTabPitch in Z (verified against solid wall so tabs NEVER poke through windows!)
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
                for (var nOff in nudgeOffsets)
                {
                    var candZ = tabZs[tabIdx] + nOff;
                    if (candZ < flh + lh * 2 || candZ + tabH > zTop - 0.3 * millimeter)
                    {
                        continue;
                    }
                    if (hasSolidWallAtZ(context, owner, basePt, bedCS, outDir, candZ + tabH / 2))
                    {
                        validZ = candZ;
                        break;
                    }
                }
                if (validZ == undefined)
                {
                    // Window opening at this Z height — skip tear-tab so nothing protrudes into the shell
                    continue;
                }

                try silent
                {
                    var tSkId = tid + ("tabSk_" ~ tabIdx);
                    var tsk = newSketchOnPlane(context, tSkId, { "sketchPlane" : finPlane });
                    skRectangle(tsk, "tRect", {
                        "firstCorner" : vector(tabInnerX, validZ),
                        "secondCorner" : vector(max(xyGap, finStartX) + tipDepth * 0.85, validZ + tabH)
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
                        tabsPlaced += 1;
                    }
                }
            }

            if (tabsPlaced == 0)
            {
                reportFeatureWarning(context, id, "Fin #" ~ (finCounter + 1) ~ " aligned with a window opening (no tear-tabs attached). Pick a contact point on a solid wall pillar.");
            }

            // Optional 2-layer bed adhesion flange (strictly outside wall)
            if (definition.enableBaseFlange)
            {
                var flangeH = flh + lh;
                var fSkId = tid + "footSk";
                var footPlane = plane(basePt, bedCS.zAxis, outDir);
                var fsk = newSketchOnPlane(context, fSkId, { "sketchPlane" : footPlane });
                var halfFoot = definition.flangeWidth + finT / 2;
                var footStartX = max(xyGap, finStartX) + 0.1 * millimeter;
                skRectangle(fsk, "footRect", {
                    "firstCorner" : vector(footStartX, -halfFoot),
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
