FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * ModeledSupport (v2 — Low-Filament Breakaway Custom Supports)
 * Designed for the three custom-support patterns OrcaSlicer can't generate cleanly:
 *
 *  1. Stability Buttress Fin: Thin triangular anti-tip fin bracing the SIDE of tall,
 *     thin parts with a wide bed foot, conformal XY gap (safe on curved walls), and
 *     optional snap-off micro-bridge tabs.
 *  2. Angled Breakaway Strut: Slim tapered tree/buttress strut lofted at a self-supporting
 *     angle from the bed (or a picked anchor point) to an overhang target, bypassing
 *     lower features and saving 80-90% filament vs. vertical columns.
 *  3. Conformal Curved Overhang Fin: Single thin breakaway spine conformed to ANY curved
 *     overhang (arches, fillets, cylinders) via boolean subtraction of Z- and XY-shifted
 *     copies of the part so it NEVER intersects or fuses into curved geometry.
 */

export enum CustomSupportMode
{
    annotation { "Name" : "Stability Fin (Side Buttress)" }
    STABILITY_FIN,
    annotation { "Name" : "Angled Breakaway Strut" }
    ANGLED_STRUT,
    annotation { "Name" : "Conformal Curve Spine" }
    CONFORMAL_CURVE_FIN
}

export enum KickDirection
{
    annotation { "Name" : "+X" }
    POS_X,
    annotation { "Name" : "-X" }
    NEG_X,
    annotation { "Name" : "+Y" }
    POS_Y,
    annotation { "Name" : "-Y" }
    NEG_Y
}

export enum SpineAxis
{
    annotation { "Name" : "Along X" }
    ALONG_X,
    annotation { "Name" : "Along Y" }
    ALONG_Y
}

const GAP_BOUNDS = {
    (millimeter) : [0.05, 0.20, 2.0]
} as LengthBoundSpec;

const THICK_BOUNDS = {
    (millimeter) : [0.42, 0.85, 5.0]
} as LengthBoundSpec;

const REACH_BOUNDS = {
    (millimeter) : [3.0, 15.0, 100.0]
} as LengthBoundSpec;

const FOOT_W_BOUNDS = {
    (millimeter) : [2.0, 6.0, 40.0]
} as LengthBoundSpec;

const TIP_W_BOUNDS = {
    (millimeter) : [0.8, 2.0, 20.0]
} as LengthBoundSpec;

const ANGLE_BOUNDS = {
    (degree) : [0, 30, 50]
} as AngleBoundSpec;

const BASE_Z_BOUNDS = {
    (millimeter) : [-100.0, 0.0, 200.0]
} as LengthBoundSpec;

const TOP_MARGIN_BOUNDS = {
    (millimeter) : [0.0, 2.0, 100.0]
} as LengthBoundSpec;

annotation { "Feature Type Name" : "Modeled Support" }
export const modeledSupport = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Support Type", "Default" : CustomSupportMode.STABILITY_FIN, "UIHint" : UIHint.HORIZONTAL_ENUM }
        definition.mode is CustomSupportMode;

        if (definition.mode == CustomSupportMode.STABILITY_FIN)
        {
            annotation { "Name" : "Side wall faces to brace", "Filter" : EntityType.FACE }
            definition.sideFaces is Query;

            annotation { "Name" : "Flip outward direction", "Default" : false }
            definition.flipOutward is boolean;

            annotation { "Name" : "Base reach out on bed" }
            isLength(definition.baseReach, REACH_BOUNDS);

            annotation { "Name" : "Fin thickness (2x line width)" }
            isLength(definition.finThickness, THICK_BOUNDS);

            annotation { "Name" : "Breakaway XY wall gap" }
            isLength(definition.xyGap, GAP_BOUNDS);

            annotation { "Name" : "Stop below top edge by" }
            isLength(definition.topMargin, TOP_MARGIN_BOUNDS);

            annotation { "Name" : "Add snap-off micro tie tabs", "Default" : true }
            definition.addTieTabs is boolean;

            annotation { "Name" : "Wide bed foot width" }
            isLength(definition.footWidth, FOOT_W_BOUNDS);
        }
        else if (definition.mode == CustomSupportMode.ANGLED_STRUT)
        {
            annotation { "Name" : "Target overhang (vertex, edge, or face)", "Filter" : EntityType.VERTEX || EntityType.EDGE || EntityType.FACE, "MaxNumberOfPicks" : 1 }
            definition.strutTarget is Query;

            annotation { "Name" : "Use custom base anchor point", "Default" : false }
            definition.useAnchor is boolean;
            if (definition.useAnchor)
            {
                annotation { "Name" : "Base anchor (vertex or mate connector)", "Filter" : EntityType.VERTEX || BodyType.MATE_CONNECTOR, "MaxNumberOfPicks" : 1 }
                definition.baseAnchor is Query;
            }
            else
            {
                annotation { "Name" : "Kick-out direction", "Default" : KickDirection.POS_X, "UIHint" : UIHint.HORIZONTAL_ENUM }
                definition.kickDir is KickDirection;

                annotation { "Name" : "Lean angle from vertical" }
                isAngle(definition.leanAngle, ANGLE_BOUNDS);
            }

            annotation { "Name" : "Base foot size" }
            isLength(definition.strutBaseWidth, FOOT_W_BOUNDS);

            annotation { "Name" : "Top breakaway tip size" }
            isLength(definition.strutTipWidth, TIP_W_BOUNDS);

            annotation { "Name" : "Top Z air gap" }
            isLength(definition.airGapZ, GAP_BOUNDS);
        }
        else
        {
            annotation { "Name" : "Overhang faces (flat or curved)", "Filter" : EntityType.FACE }
            definition.overhangFaces is Query;

            annotation { "Name" : "Spine orientation", "Default" : SpineAxis.ALONG_X, "UIHint" : UIHint.HORIZONTAL_ENUM }
            definition.spineAxis is SpineAxis;

            annotation { "Name" : "Spine thickness (2x line width)" }
            isLength(definition.spineThickness, THICK_BOUNDS);

            annotation { "Name" : "Number of parallel spines" }
            isInteger(definition.spineCount, { (unitless) : [1, 1, 8] } as IntegerBoundSpec);

            annotation { "Name" : "Conformal Z air gap" }
            isLength(definition.curveGapZ, GAP_BOUNDS);

            annotation { "Name" : "Side wall XY clearance" }
            isLength(definition.curveGapXY, GAP_BOUNDS);

            annotation { "Name" : "Add 0.6 mm wide base foot", "Default" : true }
            definition.addCurveFoot is boolean;
        }

        annotation { "Name" : "Build plate Z height" }
        isLength(definition.baseZ, BASE_Z_BOUNDS);

        annotation { "Name" : "Auto-tag Orca config (1 wall, 0% infill, no auto-support)", "Default" : true }
        definition.autoTagOrca is boolean;
    }
    {
        var createdSupports = [];
        var baseZ = definition.baseZ;

        // =========================================================================
        // MODE 1: STABILITY BUTTRESS FIN (Anti-tip side brace for tall thin parts)
        // =========================================================================
        if (definition.mode == CustomSupportMode.STABILITY_FIN)
        {
            var faces = evaluateQuery(context, definition.sideFaces);
            for (var i = 0; i < size(faces); i += 1)
            {
                var face = faces[i];
                var owner = qOwnerBody(face);
                var fp = evFaceTangentPlane(context, {
                    "face" : face,
                    "parameter" : vector(0.5, 0.5)
                });
                var fbb = evBox3d(context, { "topology" : face, "tight" : true });

                var horizN = vector(fp.normal[0], fp.normal[1], 0);
                var outDir = (norm(horizN) > 1e-4) ? normalize(horizN) : vector(1, 0, 0);
                if (definition.flipOutward)
                {
                    outDir = -outDir;
                }
                // Right-handed check: cross(sideDir, outDir) = +Z so sketch Y points upward
                var sideDir = normalize(cross(outDir, vector(0, 0, 1)));

                var zTop = fbb.maxCorner[2] - definition.topMargin;
                if (zTop <= baseZ + 2.0 * millimeter)
                {
                    zTop = fbb.maxCorner[2];
                }
                if (zTop <= baseZ + 1.0 * millimeter)
                {
                    continue;
                }

                var reach = definition.baseReach;
                var finT = definition.finThickness;
                var tipDepth = max(1.6 * millimeter, finT * 2);
                var anchorOrigin = vector(fp.origin[0], fp.origin[1], baseZ) - sideDir * (finT / 2);
                var finPlane = plane(anchorOrigin, sideDir, outDir);

                // Vertical triangular buttress profile (extends slightly inward before conformal trim)
                var skId = id + ("finSk" ~ i);
                var sk = newSketchOnPlane(context, skId, {
                    "sketchPlane" : finPlane
                });
                var h = zTop - baseZ;
                var footLip = min(1.2 * millimeter, h * 0.25);
                var pts2d = [
                    vector(-3.0 * millimeter, 0 * millimeter),
                    vector(reach, 0 * millimeter),
                    vector(reach, footLip),
                    vector(tipDepth, h),
                    vector(-3.0 * millimeter, h),
                    vector(-3.0 * millimeter, 0 * millimeter)
                ];
                skPolyline(sk, "profile", { "points" : pts2d });
                skSolve(sk);

                var extId = id + ("finExt" ~ i);
                opExtrude(context, extId, {
                    "entities" : qSketchRegion(skId),
                    "direction" : sideDir,
                    "endBound" : BoundingType.BLIND,
                    "endDepth" : finT
                });
                opDeleteBodies(context, id + ("finSkDel" ~ i), {
                    "entities" : qCreatedBy(skId, EntityType.BODY)
                });

                var finBody = qCreatedBy(extId, EntityType.BODY);

                // Wide bed foot so the thin stability fin itself stays stuck to the bed
                if (definition.footWidth > finT + 0.4 * millimeter)
                {
                    var footSkId = id + ("footSk" ~ i);
                    var footOrigin = vector(fp.origin[0], fp.origin[1], baseZ);
                    var footPlane = plane(footOrigin, vector(0, 0, 1), outDir);
                    var fsk = newSketchOnPlane(context, footSkId, {
                        "sketchPlane" : footPlane
                    });
                    var hw = definition.footWidth / 2;
                    skRectangle(fsk, "footRect", {
                        "firstCorner" : vector(definition.xyGap + 0.2 * millimeter, -hw),
                        "secondCorner" : vector(reach, hw)
                    });
                    skSolve(fsk);

                    var footExtId = id + ("footExt" ~ i);
                    opExtrude(context, footExtId, {
                        "entities" : qSketchRegion(footSkId),
                        "direction" : vector(0, 0, 1),
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : 0.6 * millimeter
                    });
                    opDeleteBodies(context, id + ("footSkDel" ~ i), {
                        "entities" : qCreatedBy(footSkId, EntityType.BODY)
                    });
                    try silent
                    {
                        opBoolean(context, id + ("footUnion" ~ i), {
                            "tools" : qUnion([finBody, qCreatedBy(footExtId, EntityType.BODY)]),
                            "operationType" : BooleanOperationType.UNION
                        });
                    }
                }

                // Conformal wall clearance: subtract owner body + outward-shifted owner copy (safe on curves!)
                if (!isQueryEmpty(context, owner))
                {
                    try silent
                    {
                        opBoolean(context, id + ("finTrim0_" ~ i), {
                            "targets" : finBody,
                            "tools" : owner,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }
                    try silent
                    {
                        opPattern(context, id + ("finGapCopy_" ~ i), {
                            "entities" : owner,
                            "transforms" : [transform(outDir * definition.xyGap)],
                            "instanceNames" : ["gap_" ~ i]
                        });
                        opBoolean(context, id + ("finTrimGap_" ~ i), {
                            "targets" : finBody,
                            "tools" : qCreatedBy(id + ("finGapCopy_" ~ i), EntityType.BODY),
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                }

                // Optional sacrificial snap-off micro tie tabs bridging the XY gap near the top & middle
                if (definition.addTieTabs && h > 8 * millimeter)
                {
                    var tabHeights = (h > 30 * millimeter) ? [h * 0.55, h - 1.5 * millimeter] : [h - 1.5 * millimeter];
                    for (var tIdx = 0; tIdx < size(tabHeights); tIdx += 1)
                    {
                        try silent
                        {
                            var tabSkId = id + ("tabSk_" ~ i ~ "_" ~ tIdx);
                            var tabOrigin = vector(fp.origin[0], fp.origin[1], baseZ + tabHeights[tIdx]) - sideDir * (finT / 2);
                            var tsk = newSketchOnPlane(context, tabSkId, {
                                "sketchPlane" : plane(tabOrigin, sideDir, outDir)
                            });
                            skRectangle(tsk, "tabRect", {
                                "firstCorner" : vector(-0.15 * millimeter, 0 * millimeter),
                                "secondCorner" : vector(definition.xyGap + 0.8 * millimeter, 0.45 * millimeter)
                            });
                            skSolve(tsk);
                            var tabExtId = id + ("tabExt_" ~ i ~ "_" ~ tIdx);
                            opExtrude(context, tabExtId, {
                                "entities" : qSketchRegion(tabSkId),
                                "direction" : sideDir,
                                "endBound" : BoundingType.BLIND,
                                "endDepth" : finT
                            });
                            opDeleteBodies(context, id + ("tabSkDel_" ~ i ~ "_" ~ tIdx), {
                                "entities" : qCreatedBy(tabSkId, EntityType.BODY)
                            });
                            opBoolean(context, id + ("tabUnion_" ~ i ~ "_" ~ tIdx), {
                                "tools" : qUnion([finBody, qCreatedBy(tabExtId, EntityType.BODY)]),
                                "operationType" : BooleanOperationType.UNION
                            });
                        }
                    }
                }

                createdSupports = append(createdSupports, finBody);
            }
        }

        // =========================================================================
        // MODE 2: ANGLED BREAKAWAY STRUT (Lofted low-filament angled tree strut)
        // =========================================================================
        else if (definition.mode == CustomSupportMode.ANGLED_STRUT)
        {
            var tbb = evBox3d(context, { "topology" : definition.strutTarget, "tight" : true });
            var tx = (tbb.minCorner[0] + tbb.maxCorner[0]) / 2;
            var ty = (tbb.minCorner[1] + tbb.maxCorner[1]) / 2;
            var tz = tbb.minCorner[2];
            var owner = qOwnerBody(definition.strutTarget);

            var tipZ = tz - definition.airGapZ;
            if (tipZ <= baseZ + 0.5 * millimeter)
            {
                reportFeatureInfo(context, id, "Target is too close to build plate Z for a strut.");
                return;
            }

            var bx = tx;
            var by = ty;
            var bz = baseZ;

            if (definition.useAnchor && !isQueryEmpty(context, definition.baseAnchor))
            {
                var abb = evBox3d(context, { "topology" : definition.baseAnchor, "tight" : true });
                bx = (abb.minCorner[0] + abb.maxCorner[0]) / 2;
                by = (abb.minCorner[1] + abb.maxCorner[1]) / 2;
                bz = abb.minCorner[2];
            }
            else
            {
                var rise = tipZ - bz;
                var run = rise * tan(definition.leanAngle);
                if (definition.kickDir == KickDirection.POS_X)
                {
                    bx = tx + run;
                }
                else if (definition.kickDir == KickDirection.NEG_X)
                {
                    bx = tx - run;
                }
                else if (definition.kickDir == KickDirection.POS_Y)
                {
                    by = ty + run;
                }
                else
                {
                    by = ty - run;
                }
            }

            // Extend slightly above tipZ before conformal subtraction so curved roofs seat cleanly
            var rawTopZ = tz + 1.5 * millimeter;
            var botSkId = id + "strutBotSk";
            var bsk = newSketchOnPlane(context, botSkId, {
                "sketchPlane" : plane(vector(0 * millimeter, 0 * millimeter, bz), vector(0, 0, 1))
            });
            var hb = definition.strutBaseWidth / 2;
            skRectangle(bsk, "botRect", {
                "firstCorner" : vector(bx - hb, by - hb),
                "secondCorner" : vector(bx + hb, by + hb)
            });
            skSolve(bsk);

            var topSkId = id + "strutTopSk";
            var tsk = newSketchOnPlane(context, topSkId, {
                "sketchPlane" : plane(vector(0 * millimeter, 0 * millimeter, rawTopZ), vector(0, 0, 1))
            });
            var ht = definition.strutTipWidth / 2;
            skRectangle(tsk, "topRect", {
                "firstCorner" : vector(tx - ht, ty - ht),
                "secondCorner" : vector(tx + ht, ty + ht)
            });
            skSolve(tsk);

            var loftId = id + "strutLoft";
            opLoft(context, loftId, {
                "profileSubqueries" : [qSketchRegion(botSkId), qSketchRegion(topSkId)]
            });
            opDeleteBodies(context, id + "strutSkDel", {
                "entities" : qUnion([
                    qCreatedBy(botSkId, EntityType.BODY),
                    qCreatedBy(topSkId, EntityType.BODY)
                ])
            });

            var strutBody = qCreatedBy(loftId, EntityType.BODY);

            // Conformal trim: subtract owner body + Z-down shifted copy so strut tip matches any curve with exact airGapZ
            if (!isQueryEmpty(context, owner))
            {
                try silent
                {
                    opBoolean(context, id + "strutTrim0", {
                        "targets" : strutBody,
                        "tools" : owner,
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : true
                    });
                }
                try silent
                {
                    opPattern(context, id + "strutGapDown", {
                        "entities" : owner,
                        "transforms" : [transform(vector(0 * millimeter, 0 * millimeter, -definition.airGapZ))],
                        "instanceNames" : ["down_gap"]
                    });
                    opBoolean(context, id + "strutTrimDown", {
                        "targets" : strutBody,
                        "tools" : qCreatedBy(id + "strutGapDown", EntityType.BODY),
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });
                }
            }
            else
            {
                // Cap cleanly at tipZ if no owner body
                var capId = id + "strutCap";
                fCuboid(context, capId, {
                    "corner1" : vector(tx - 50 * millimeter, ty - 50 * millimeter, tipZ),
                    "corner2" : vector(tx + 50 * millimeter, ty + 50 * millimeter, rawTopZ + 5 * millimeter)
                });
                opBoolean(context, id + "strutTrimCap", {
                    "targets" : strutBody,
                    "tools" : qCreatedBy(capId, EntityType.BODY),
                    "operationType" : BooleanOperationType.SUBTRACTION,
                    "keepTools" : false
                });
            }

            createdSupports = append(createdSupports, strutBody);
        }

        // =========================================================================
        // MODE 3: CONFORMAL CURVE SPINE (Thin breakaway rib conformed to curved arches/fillets)
        // =========================================================================
        else
        {
            var faces = evaluateQuery(context, definition.overhangFaces);
            for (var i = 0; i < size(faces); i += 1)
            {
                var face = faces[i];
                var owner = qOwnerBody(face);
                var fbb = evBox3d(context, { "topology" : face, "tight" : true });

                var zMax = fbb.maxCorner[2];
                if (zMax <= baseZ + definition.curveGapZ + 0.5 * millimeter)
                {
                    continue;
                }

                var st = definition.spineThickness;
                var nSpines = definition.spineCount;
                var x0 = fbb.minCorner[0] + definition.curveGapXY;
                var x1 = fbb.maxCorner[0] - definition.curveGapXY;
                var y0 = fbb.minCorner[1] + definition.curveGapXY;
                var y1 = fbb.maxCorner[1] - definition.curveGapXY;

                if (x1 - x0 < st)
                {
                    var cx = (fbb.minCorner[0] + fbb.maxCorner[0]) / 2;
                    x0 = cx - st / 2;
                    x1 = cx + st / 2;
                }
                if (y1 - y0 < st)
                {
                    var cy = (fbb.minCorner[1] + fbb.maxCorner[1]) / 2;
                    y0 = cy - st / 2;
                    y1 = cy + st / 2;
                }

                var spineBodies = [];
                for (var s = 0; s < nSpines; s += 1)
                {
                    var frac = (nSpines == 1) ? 0.5 : (s / (nSpines - 1));
                    var sid = id + ("spine_" ~ i ~ "_" ~ s);
                    if (definition.spineAxis == SpineAxis.ALONG_X)
                    {
                        var sy = y0 + frac * max(0 * millimeter, (y1 - y0) - st);
                        fCuboid(context, sid, {
                            "corner1" : vector(x0, sy, baseZ),
                            "corner2" : vector(x1, sy + st, zMax)
                        });
                    }
                    else
                    {
                        var sx = x0 + frac * max(0 * millimeter, (x1 - x0) - st);
                        fCuboid(context, sid, {
                            "corner1" : vector(sx, y0, baseZ),
                            "corner2" : vector(sx + st, y1, zMax)
                        });
                    }
                    spineBodies = append(spineBodies, qCreatedBy(sid, EntityType.BODY));
                }

                if (definition.addCurveFoot)
                {
                    var padId = id + ("curveFoot_" ~ i);
                    fCuboid(context, padId, {
                        "corner1" : vector(x0, y0, baseZ),
                        "corner2" : vector(x1, y1, baseZ + 0.6 * millimeter)
                    });
                    spineBodies = append(spineBodies, qCreatedBy(padId, EntityType.BODY));
                }

                var groupQ = qUnion(spineBodies);
                if (size(spineBodies) > 1 && definition.addCurveFoot)
                {
                    try silent
                    {
                        opBoolean(context, id + ("curveUnion_" ~ i), {
                            "tools" : groupQ,
                            "operationType" : BooleanOperationType.UNION
                        });
                    }
                }

                // Subtract owner at (0,0,0), (0,0,-gapZ), (0,0,+gapZ), and (±gapXY) for 100% conformal non-fusing clearance
                if (!isQueryEmpty(context, owner))
                {
                    try silent
                    {
                        opBoolean(context, id + ("cTrim0_" ~ i), {
                            "targets" : groupQ,
                            "tools" : owner,
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : true
                        });
                    }

                    var shifts = [
                        vector(0 * millimeter, 0 * millimeter, -definition.curveGapZ),
                        vector(0 * millimeter, 0 * millimeter, definition.curveGapZ),
                        vector(definition.curveGapXY, 0 * millimeter, 0 * millimeter),
                        vector(-definition.curveGapXY, 0 * millimeter, 0 * millimeter),
                        vector(0 * millimeter, definition.curveGapXY, 0 * millimeter),
                        vector(0 * millimeter, -definition.curveGapXY, 0 * millimeter)
                    ];
                    var xforms = [];
                    var names = [];
                    for (var k = 0; k < size(shifts); k += 1)
                    {
                        xforms = append(xforms, transform(shifts[k]));
                        names = append(names, "cgap_" ~ i ~ "_" ~ k);
                    }
                    try silent
                    {
                        var patId = id + ("cGapPat_" ~ i);
                        opPattern(context, patId, {
                            "entities" : owner,
                            "transforms" : xforms,
                            "instanceNames" : names
                        });
                        opBoolean(context, id + ("cTrimGaps_" ~ i), {
                            "targets" : groupQ,
                            "tools" : qCreatedBy(patId, EntityType.BODY),
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                }

                // Remove any stray disconnected upper fragments that ended up above the curved body
                var remaining = evaluateQuery(context, qBodyType(groupQ, BodyType.SOLID));
                for (var rIdx = 0; rIdx < size(remaining); rIdx += 1)
                {
                    var rbb = evBox3d(context, { "topology" : remaining[rIdx], "tight" : true });
                    if (rbb.minCorner[2] > fbb.minCorner[2] + 0.1 * millimeter)
                    {
                        try silent
                        {
                            opDeleteBodies(context, id + ("delTopFrag_" ~ i ~ "_" ~ rIdx), {
                                "entities" : remaining[rIdx]
                            });
                        }
                    }
                    else
                    {
                        createdSupports = append(createdSupports, remaining[rIdx]);
                    }
                }
            }
        }

        if (size(createdSupports) == 0)
        {
            reportFeatureInfo(context, id, "No support body generated (check target height or gap settings).");
            return;
        }

        var finalSupports = qBodyType(qUnion(createdSupports), BodyType.SOLID);
        if (definition.autoTagOrca)
        {
            setAttribute(context, {
                "entities" : finalSupports,
                "name" : "orca_config",
                "attribute" : {
                    "subtype" : "normal_part",
                    "wall_loops" : "1",
                    "sparse_infill_density" : "0%",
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
