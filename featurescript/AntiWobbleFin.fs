FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * AntiWobbleFin (Curved-Wall-Safe Side Stability Buttress for Tall/Thin Prints)
 *
 * Generates thin, self-supporting stability fins that conform cleanly to planar,
 * curved, and cylindrical side walls with an exact XY clearance gap, spaced
 * snap-off micro tear-tabs, and an optional 2-layer bed adhesion flange.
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

            // Optional 2-layer bed adhesion flange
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
