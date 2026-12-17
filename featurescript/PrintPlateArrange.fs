FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * PrintPlateArrange (v2.0 — Rigid Assembly/Companion Grouping & Multi-Plate Overflow)
 * Orients each part group (primary body + Composite Part siblings + companion modifiers,
 * blockers, Smart Drums, and Anti-Wobble Fins) rigidly onto Z = 0 using picked planar
 * bottom faces, grounds each group independently, packs by descending depth/area centered
 * on the build plate, and automatically spills overflowing parts onto numbered Plate 2+
 * layouts with merge-on-write `plate` (and optional `keep_bed_xy`) `orca_config` tagging.
 */

export enum BedPreset
{
    annotation { "Name" : "Prusa MINI (180 x 180 x 180 mm)" }
    PRUSA_MINI,
    annotation { "Name" : "250 x 250 x 250 mm" }
    BED_250,
    annotation { "Name" : "256 x 256 x 256 mm" }
    BED_256,
    annotation { "Name" : "Custom" }
    CUSTOM
}

const BED_DIM_BOUNDS = {
    (millimeter) : [50, 180, 1000]
} as LengthBoundSpec;

const SPACING_BOUNDS = {
    (millimeter) : [0, 8, 100]
} as LengthBoundSpec;

/**
 * Read and merge all `orca_config` attributes on a single body.
 */
function readMergedOrcaConfig(context is Context, body is Query) returns map
{
    var merged = {};
    var attrs = getAttributes(context, {
        "entities" : body,
        "name" : "orca_config"
    });
    for (var attr in attrs)
    {
        if (attr is map)
        {
            for (var entry in attr)
            {
                merged[entry.key] = entry.value;
            }
        }
    }
    return merged;
}

/**
 * Merge-on-write patch into each body's `orca_config` attribute without losing prior keys.
 */
function mergeAndSetOrcaConfig(context is Context, bodyQ is Query, patch is map)
{
    var bodies = evaluateQuery(context, bodyQ);
    for (var b in bodies)
    {
        var merged = readMergedOrcaConfig(context, b);
        for (var entry in patch)
        {
            merged[entry.key] = entry.value;
        }
        setAttribute(context, {
            "entities" : b,
            "name" : "orca_config",
            "attribute" : merged
        });
    }
}

function isCompanionBody(context is Context, body is Query, cfg is map) returns boolean
{
    if (cfg["orca_parent_id"] is string && cfg["orca_parent_id"] != "")
    {
        return true;
    }
    if (cfg["orca_support_role"] is string && cfg["orca_support_role"] != "")
    {
        return true;
    }
    var roleAttrs = getAttributes(context, {
        "entities" : body,
        "name" : "orca_support_role"
    });
    if (size(roleAttrs) > 0)
    {
        return true;
    }
    if (cfg["subtype"] is string && cfg["subtype"] != "normal_part")
    {
        return true;
    }
    return false;
}

function isPrintableBody(cfg is map) returns boolean
{
    if (cfg["subtype"] is string && cfg["subtype"] != "normal_part")
    {
        return false;
    }
    return true;
}

/**
 * Draw crisp vector wire digits (0-9) on Z = 0 to number multi-plate bed outlines.
 */
function drawWireDigit(context is Context, id is Id, digit is number, ox is ValueWithUnits, oy is ValueWithUnits, h is ValueWithUnits) returns array
{
    var z0 = 0 * millimeter;
    var w = h * 0.6;
    var hm = h * 0.5;
    var strokes = [];
    if (digit == 0)
    {
        strokes = [[vector(z0, z0), vector(w, z0), vector(w, h), vector(z0, h), vector(z0, z0)]];
    }
    else if (digit == 1)
    {
        strokes = [[vector(w * 0.5, z0), vector(w * 0.5, h)]];
    }
    else if (digit == 2)
    {
        strokes = [[vector(z0, h), vector(w, h), vector(w, hm), vector(z0, hm), vector(z0, z0), vector(w, z0)]];
    }
    else if (digit == 3)
    {
        strokes = [[vector(z0, h), vector(w, h), vector(w, z0), vector(z0, z0)], [vector(z0, hm), vector(w, hm)]];
    }
    else if (digit == 4)
    {
        strokes = [[vector(z0, h), vector(z0, hm), vector(w, hm)], [vector(w, h), vector(w, z0)]];
    }
    else if (digit == 5)
    {
        strokes = [[vector(w, h), vector(z0, h), vector(z0, hm), vector(w, hm), vector(w, z0), vector(z0, z0)]];
    }
    else if (digit == 6)
    {
        strokes = [[vector(w, h), vector(z0, h), vector(z0, z0), vector(w, z0), vector(w, hm), vector(z0, hm)]];
    }
    else if (digit == 7)
    {
        strokes = [[vector(z0, h), vector(w, h), vector(w * 0.35, z0)]];
    }
    else if (digit == 8)
    {
        strokes = [[vector(z0, z0), vector(w, z0), vector(w, h), vector(z0, h), vector(z0, z0)], [vector(z0, hm), vector(w, hm)]];
    }
    else if (digit == 9)
    {
        strokes = [[vector(z0, z0), vector(w, z0), vector(w, h), vector(z0, h), vector(z0, hm), vector(w, hm)]];
    }

    var created = [];
    for (var sIdx = 0; sIdx < size(strokes); sIdx += 1)
    {
        var pts3 = [];
        for (var p2 in strokes[sIdx])
        {
            pts3 = append(pts3, vector(ox + p2[0], oy + p2[1], 0 * millimeter));
        }
        var sId = id + ("st_" ~ sIdx);
        opPolyline(context, sId, { "points" : pts3 });
        created = append(created, qCreatedBy(sId, EntityType.BODY));
    }
    return created;
}

function drawWireNumber(context is Context, id is Id, num is number, centerX is ValueWithUnits, baseY is ValueWithUnits, h is ValueWithUnits) returns array
{
    var digits = [];
    var n = floor(num);
    if (n <= 0)
    {
        digits = [0];
    }
    else
    {
        var rev = [];
        while (n > 0)
        {
            rev = append(rev, n % 10);
            n = floor(n / 10);
        }
        for (var i = size(rev) - 1; i >= 0; i -= 1)
        {
            digits = append(digits, rev[i]);
        }
    }

    var w = h * 0.6;
    var gap = h * 0.3;
    var totalW = size(digits) * w + max(0, size(digits) - 1) * gap;
    var curX = centerX - totalW / 2;
    var wires = [];
    for (var dIdx = 0; dIdx < size(digits); dIdx += 1)
    {
        var dWires = drawWireDigit(context, id + ("d_" ~ dIdx), digits[dIdx], curX, baseY, h);
        for (var dw in dWires)
        {
            wires = append(wires, dw);
        }
        curX = curX + w + gap;
    }
    return wires;
}

annotation { "Feature Type Name" : "Print Plate Arrange" }
export const printPlateArrange = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Parts to arrange", "Filter" : EntityType.BODY && (BodyType.SOLID || BodyType.COMPOSITE) }
        definition.parts is Query;

        annotation { "Name" : "Bottom faces (optional - pick up to 1 planar face per part)", "Filter" : EntityType.FACE && GeometryType.PLANE }
        definition.bottomFaces is Query;

        annotation { "Name" : "Auto-pack parts in XY grid", "Default" : true }
        definition.autoPack is boolean;
        if (definition.autoPack)
        {
            annotation { "Name" : "Part spacing" }
            isLength(definition.spacing, SPACING_BOUNDS);

            annotation { "Name" : "Auto-split overflow onto multiple plates", "Default" : true }
            definition.autoSplitPlates is boolean;
        }

        annotation { "Name" : "Preserve exact bed XY (keep_bed_xy)", "Default" : false }
        definition.preserveBedXY is boolean;

        annotation { "Name" : "Build plate preset", "Default" : BedPreset.PRUSA_MINI }
        definition.bedPreset is BedPreset;
        if (definition.bedPreset == BedPreset.CUSTOM)
        {
            annotation { "Name" : "Bed Width (X)" }
            isLength(definition.bedWidth, BED_DIM_BOUNDS);

            annotation { "Name" : "Bed Depth (Y)" }
            isLength(definition.bedDepth, BED_DIM_BOUNDS);

            annotation { "Name" : "Max Print Height (Z)" }
            isLength(definition.bedHeight, BED_DIM_BOUNDS);
        }

        annotation { "Name" : "Show build plate outline (wire)", "Default" : true }
        definition.showBedOutline is boolean;
    }
    {
        var bedW = 180 * millimeter;
        var bedD = 180 * millimeter;
        var bedH = 180 * millimeter;
        if (definition.bedPreset == BedPreset.BED_250)
        {
            bedW = 250 * millimeter;
            bedD = 250 * millimeter;
            bedH = 250 * millimeter;
        }
        else if (definition.bedPreset == BedPreset.BED_256)
        {
            bedW = 256 * millimeter;
            bedD = 256 * millimeter;
            bedH = 256 * millimeter;
        }
        else if (definition.bedPreset == BedPreset.CUSTOM)
        {
            bedW = definition.bedWidth;
            bedD = definition.bedDepth;
            bedH = (definition.bedHeight != undefined) ? definition.bedHeight : 180 * millimeter;
        }

        // =====================================================================
        // 1. RESOLVE SEED BODIES & RIGID GROUPS
        //    Each rigid group combines:
        //      (a) Primary body (or closed Composite Part)
        //      (b) Sibling constituent bodies sharing a Composite Part
        //      (c) Companion bodies bound via `orca_parent_id`, matching
        //          `orca_assembly`, or spatial touch/clearance (<= 2.0 mm)
        // =====================================================================
        var seedSolidsQ = qUnion([
            qModifiableEntityFilter(qBodyType(definition.parts, BodyType.SOLID)),
            qModifiableEntityFilter(qContainedInCompositeParts(qBodyType(definition.parts, BodyType.COMPOSITE))),
            qModifiableEntityFilter(qBodyType(qOwnerBody(definition.bottomFaces), BodyType.SOLID))
        ]);
        var seedCompositesQ = qUnion([
            qBodyType(definition.parts, BodyType.COMPOSITE),
            qBodyType(qOwnerBody(definition.bottomFaces), BodyType.COMPOSITE),
            qCompositePartsContaining(qOwnerBody(definition.bottomFaces)),
            qCompositePartsContaining(seedSolidsQ)
        ]);

        // Pull in any sibling modifiable solids from open composite parts
        var openCompConstituentsQ = qModifiableEntityFilter(qContainedInCompositeParts(seedCompositesQ));
        var allSeedSolids = evaluateQuery(context, qUnion([seedSolidsQ, openCompConstituentsQ]));

        // Identify closed composites (composites whose constituents are NOT independently modifiable)
        var seedComposites = evaluateQuery(context, seedCompositesQ);
        var closedComposites = [];
        var compTidToGroupIdx = {};

        var groups = [];
        var tidToGroupIdx = {};
        var assemblyToGroupIdx = {};
        var seedTidSet = {};

        for (var comp in seedComposites)
        {
            var modConst = evaluateQuery(context, qModifiableEntityFilter(qContainedInCompositeParts(comp)));
            if (size(modConst) == 0)
            {
                closedComposites = append(closedComposites, comp);
            }
        }

        // Seed groups for closed composites first
        for (var cc in closedComposites)
        {
            var ccTid = transientQueriesToStrings([cc])[0];
            if (tidToGroupIdx[ccTid] != undefined)
            {
                continue;
            }
            var cfg = readMergedOrcaConfig(context, cc);
            var gIdx = size(groups);
            tidToGroupIdx[ccTid] = gIdx;
            seedTidSet[ccTid] = true;
            compTidToGroupIdx[ccTid] = gIdx;
            if (cfg["orca_assembly"] is string && cfg["orca_assembly"] != "")
            {
                assemblyToGroupIdx[cfg["orca_assembly"]] = gIdx;
            }
            groups = append(groups, {
                "transformBodies" : [cc],
                "primaryBodies" : [cc],
                "printableBodies" : isPrintableBody(cfg) ? [cc] : [],
                "memberTids" : [ccTid],
                "isComposite" : true
            });
        }

        // Classify seed solid bodies into primary vs companion
        var seedCompanions = [];
        for (var s in allSeedSolids)
        {
            var sTid = transientQueriesToStrings([s])[0];
            if (seedTidSet[sTid] == true)
            {
                continue;
            }
            seedTidSet[sTid] = true;
            var cfg = readMergedOrcaConfig(context, s);

            // Check if this solid belongs to an open Composite Part
            var parentComps = evaluateQuery(context, qCompositePartsContaining(s));
            var existingGIdx = undefined;
            var compTids = [];
            for (var pc in parentComps)
            {
                var pcTid = transientQueriesToStrings([pc])[0];
                compTids = append(compTids, pcTid);
                if (compTidToGroupIdx[pcTid] != undefined)
                {
                    existingGIdx = compTidToGroupIdx[pcTid];
                }
            }

            if (existingGIdx == undefined && cfg["orca_assembly"] is string && cfg["orca_assembly"] != "")
            {
                if (assemblyToGroupIdx[cfg["orca_assembly"]] != undefined)
                {
                    existingGIdx = assemblyToGroupIdx[cfg["orca_assembly"]];
                }
            }

            if (existingGIdx != undefined)
            {
                groups[existingGIdx].transformBodies = append(groups[existingGIdx].transformBodies, s);
                groups[existingGIdx].memberTids = append(groups[existingGIdx].memberTids, sTid);
                if (!isCompanionBody(context, s, cfg))
                {
                    groups[existingGIdx].primaryBodies = append(groups[existingGIdx].primaryBodies, s);
                }
                if (isPrintableBody(cfg))
                {
                    groups[existingGIdx].printableBodies = append(groups[existingGIdx].printableBodies, s);
                }
                tidToGroupIdx[sTid] = existingGIdx;
                for (var ct in compTids)
                {
                    compTidToGroupIdx[ct] = existingGIdx;
                }
            }
            else if (isCompanionBody(context, s, cfg) && size(parentComps) == 0)
            {
                seedCompanions = append(seedCompanions, {
                    "body" : s,
                    "tid" : sTid,
                    "cfg" : cfg,
                    "explicit" : true
                });
            }
            else
            {
                var gIdx = size(groups);
                tidToGroupIdx[sTid] = gIdx;
                for (var ct in compTids)
                {
                    compTidToGroupIdx[ct] = gIdx;
                }
                if (cfg["orca_assembly"] is string && cfg["orca_assembly"] != "")
                {
                    assemblyToGroupIdx[cfg["orca_assembly"]] = gIdx;
                }
                var isComp = isCompanionBody(context, s, cfg);
                groups = append(groups, {
                    "transformBodies" : [s],
                    "primaryBodies" : isComp ? [] : [s],
                    "printableBodies" : isPrintableBody(cfg) ? [s] : [],
                    "memberTids" : [sTid],
                    "isComposite" : (size(parentComps) > 0)
                });
            }
        }

        // Auto-discover unselected companion bodies in the Part Studio (e.g., MOD_*, SUP_*, blockers)
        var taggedStudioBodies = evaluateQuery(context, qUnion([
            qHasAttribute(qAllModifiableSolidBodies(), "orca_config"),
            qHasAttribute(qAllModifiableSolidBodies(), "orca_support_role")
        ]));
        var allCompanions = seedCompanions;
        for (var tb in taggedStudioBodies)
        {
            var tbTid = transientQueriesToStrings([tb])[0];
            if (seedTidSet[tbTid] == true)
            {
                continue;
            }
            var tbCfg = readMergedOrcaConfig(context, tb);
            if (isCompanionBody(context, tb, tbCfg))
            {
                allCompanions = append(allCompanions, {
                    "body" : tb,
                    "tid" : tbTid,
                    "cfg" : tbCfg,
                    "explicit" : false
                });
            }
        }

        // Precompute primary group bboxes once for fast spatial companion matching
        var groupInitBBs = [];
        for (var gIdx = 0; gIdx < size(groups); gIdx += 1)
        {
            var qG = qUnion(groups[gIdx].transformBodies);
            groupInitBBs = append(groupInitBBs, evBox3d(context, { "topology" : qG, "tight" : true }));
        }

        // Attach each companion to its owning rigid group
        var touchTol = 2.0 * millimeter;
        for (var compItem in allCompanions)
        {
            var cBody = compItem.body;
            var cTid = compItem.tid;
            var cCfg = compItem.cfg;
            var matchedGIdx = undefined;

            // Tier 1: Explicit orca_parent_id match
            if (cCfg["orca_parent_id"] is string && cCfg["orca_parent_id"] != "")
            {
                matchedGIdx = tidToGroupIdx[cCfg["orca_parent_id"]];
            }

            // Tier 2: Explicit orca_assembly match
            if (matchedGIdx == undefined && cCfg["orca_assembly"] is string && cCfg["orca_assembly"] != "")
            {
                matchedGIdx = assemblyToGroupIdx[cCfg["orca_assembly"]];
            }

            // Tier 3: Spatial touch / support-clearance match against primary groups
            if (matchedGIdx == undefined && size(groups) > 0)
            {
                var cBB = evBox3d(context, { "topology" : cBody, "tight" : true });
                var bestDist = touchTol + 0.01 * millimeter;
                for (var gIdx = 0; gIdx < size(groups); gIdx += 1)
                {
                    var gBB = groupInitBBs[gIdx];
                    if (cBB.maxCorner[0] + touchTol < gBB.minCorner[0] ||
                        cBB.minCorner[0] - touchTol > gBB.maxCorner[0] ||
                        cBB.maxCorner[1] + touchTol < gBB.minCorner[1] ||
                        cBB.minCorner[1] - touchTol > gBB.maxCorner[1] ||
                        cBB.maxCorner[2] + touchTol < gBB.minCorner[2] ||
                        cBB.minCorner[2] - touchTol > gBB.maxCorner[2])
                    {
                        continue;
                    }
                    try silent
                    {
                        var refQ = (size(groups[gIdx].primaryBodies) > 0)
                            ? qUnion(groups[gIdx].primaryBodies)
                            : qUnion(groups[gIdx].transformBodies);
                        var dRes = evDistance(context, { "side0" : cBody, "side1" : refQ });
                        if (dRes.distance < bestDist)
                        {
                            bestDist = dRes.distance;
                            matchedGIdx = gIdx;
                        }
                    }
                }
            }

            if (matchedGIdx != undefined)
            {
                groups[matchedGIdx].transformBodies = append(groups[matchedGIdx].transformBodies, cBody);
                groups[matchedGIdx].memberTids = append(groups[matchedGIdx].memberTids, cTid);
                if (isPrintableBody(cCfg))
                {
                    groups[matchedGIdx].printableBodies = append(groups[matchedGIdx].printableBodies, cBody);
                }
                tidToGroupIdx[cTid] = matchedGIdx;
            }
            else if (compItem.explicit)
            {
                // Explicitly selected standalone body (no matching primary) — keep as its own group
                var newIdx = size(groups);
                tidToGroupIdx[cTid] = newIdx;
                groups = append(groups, {
                    "transformBodies" : [cBody],
                    "primaryBodies" : [cBody],
                    "printableBodies" : isPrintableBody(cCfg) ? [cBody] : [],
                    "memberTids" : [cTid],
                    "isComposite" : false
                });
            }
        }

        if (size(groups) == 0)
        {
            reportFeatureWarning(context, id, "No solid or composite parts selected to arrange.");
            return;
        }

        // =====================================================================
        // 2. ORIENT EACH RIGID GROUP BY ITS PICKED PLANAR BOTTOM FACE (-Z)
        // =====================================================================
        var orientedGroups = {};
        if (!isQueryEmpty(context, definition.bottomFaces))
        {
            var pickedFaces = evaluateQuery(context, definition.bottomFaces);
            for (var fIdx = 0; fIdx < size(pickedFaces); fIdx += 1)
            {
                var face = pickedFaces[fIdx];
                var facePlane = undefined;
                try silent
                {
                    facePlane = evPlane(context, { "face" : face });
                }
                if (facePlane == undefined)
                {
                    reportFeatureWarning(context, id, "Skipped non-planar bottom face #" ~ (fIdx + 1) ~ ": pick a planar face to orient onto Z = 0.");
                    continue;
                }

                var ownerBodies = evaluateQuery(context, qOwnerBody(face));
                if (size(ownerBodies) == 0)
                {
                    continue;
                }
                var ownerTid = transientQueriesToStrings([ownerBodies[0]])[0];
                var gIdx = tidToGroupIdx[ownerTid];
                if (gIdx == undefined)
                {
                    var ownerComps = evaluateQuery(context, qCompositePartsContaining(ownerBodies[0]));
                    for (var oc in ownerComps)
                    {
                        var ocTid = transientQueriesToStrings([oc])[0];
                        if (compTidToGroupIdx[ocTid] != undefined)
                        {
                            gIdx = compTidToGroupIdx[ocTid];
                            break;
                        }
                    }
                }
                if (gIdx == undefined)
                {
                    continue;
                }
                if (orientedGroups[gIdx] == true)
                {
                    continue;
                }
                orientedGroups[gIdx] = true;

                var zTarget = vector(0, 0, -1);
                var xCandidate = facePlane.x - dot(facePlane.x, zTarget) * zTarget;
                var xTarget = (norm(xCandidate) > 1e-4) ? normalize(xCandidate) : vector(1, 0, 0);
                var targetCS = coordSystem(facePlane.origin, xTarget, zTarget);
                var fromCS = coordSystem(facePlane.origin, facePlane.x, facePlane.normal);
                var rotXform = toWorld(targetCS) * fromWorld(fromCS);

                opTransform(context, id + ("orientGrp_" ~ fIdx), {
                    "bodies" : qUnion(groups[gIdx].transformBodies),
                    "transform" : rotXform
                });
            }
        }

        // =====================================================================
        // 3. COMPUTE POST-ORIENTATION PRINTABLE BOUNDS FOR EACH RIGID GROUP
        // =====================================================================
        var groupMetrics = [];
        for (var gIdx = 0; gIdx < size(groups); gIdx += 1)
        {
            var groundQ = (size(groups[gIdx].printableBodies) > 0)
                ? qUnion(groups[gIdx].printableBodies)
                : qUnion(groups[gIdx].transformBodies);
            var bb = evBox3d(context, { "topology" : groundQ, "tight" : true });
            var w = bb.maxCorner[0] - bb.minCorner[0];
            var d = bb.maxCorner[1] - bb.minCorner[1];
            var h = bb.maxCorner[2] - bb.minCorner[2];
            groupMetrics = append(groupMetrics, {
                "gIdx" : gIdx,
                "groundQ" : groundQ,
                "transformQ" : qUnion(groups[gIdx].transformBodies),
                "bb" : bb,
                "w" : w,
                "d" : d,
                "h" : h,
                "area" : (w / millimeter) * (d / millimeter)
            });
        }

        // =====================================================================
        // 4. PACK / GROUND RIGID GROUPS (WITH MULTI-PLATE OVERFLOW)
        // =====================================================================
        var numPlates = 1;
        var plateSpacingX = bedW + 30 * millimeter;
        var platePlacements = {}; // plateNum -> array of groupMetrics
        platePlacements[1] = [];

        if (definition.autoPack == true && size(groupMetrics) > 1)
        {
            var spacing = definition.spacing;
            var margin = 5 * millimeter;
            var splitPlates = (definition.autoSplitPlates == true);

            // Sort groups by descending depth, then descending area (strict weak ordering)
            var sorted = sort(groupMetrics, function(a, b)
            {
                if (a.d > b.d)
                {
                    return -1;
                }
                if (a.d < b.d)
                {
                    return 1;
                }
                if (a.area > b.area)
                {
                    return -1;
                }
                if (a.area < b.area)
                {
                    return 1;
                }
                return 0;
            });

            var curPlate = 1;
            var curX = -bedW / 2 + margin;
            var curY = -bedD / 2 + margin;
            var rowMaxY = 0 * millimeter;
            var plateItems = []; // [{ "plate" : curPlate, "items" : [{ "m" : m, "lx" : ..., "ly" : ... }] }]
            var curPlateList = [];

            for (var i = 0; i < size(sorted); i += 1)
            {
                var m = sorted[i];

                if (curX + m.w > bedW / 2 - margin && curX > -bedW / 2 + margin)
                {
                    curX = -bedW / 2 + margin;
                    curY = curY + rowMaxY + spacing;
                    rowMaxY = 0 * millimeter;
                }

                if (splitPlates && (curY + m.d > bedD / 2 - margin) && size(curPlateList) > 0)
                {
                    plateItems = append(plateItems, {
                        "plateNum" : curPlate,
                        "items" : curPlateList
                    });
                    curPlate += 1;
                    curPlateList = [];
                    curX = -bedW / 2 + margin;
                    curY = -bedD / 2 + margin;
                    rowMaxY = 0 * millimeter;
                }

                curPlateList = append(curPlateList, {
                    "m" : m,
                    "lx" : curX,
                    "ly" : curY
                });

                curX = curX + m.w + spacing;
                if (m.d > rowMaxY)
                {
                    rowMaxY = m.d;
                }
            }

            if (size(curPlateList) > 0)
            {
                plateItems = append(plateItems, {
                    "plateNum" : curPlate,
                    "items" : curPlateList
                });
            }
            numPlates = size(plateItems);

            // Center each plate's packed layout on its own bed center and apply transforms
            var opIdx = 0;
            for (var pInfo in plateItems)
            {
                var pNum = pInfo.plateNum;
                var items = pInfo.items;
                var minX = items[0].lx;
                var maxX = items[0].lx + items[0].m.w;
                var minY = items[0].ly;
                var maxY = items[0].ly + items[0].m.d;

                for (var it in items)
                {
                    if (it.lx < minX)
                    {
                        minX = it.lx;
                    }
                    if (it.lx + it.m.w > maxX)
                    {
                        maxX = it.lx + it.m.w;
                    }
                    if (it.ly < minY)
                    {
                        minY = it.ly;
                    }
                    if (it.ly + it.m.d > maxY)
                    {
                        maxY = it.ly + it.m.d;
                    }
                }

                var plateCenterX = (pNum - 1) * plateSpacingX;
                var shiftX = plateCenterX - (minX + maxX) / 2;
                var shiftY = -(minY + maxY) / 2;
                var pMetrics = [];

                for (var it in items)
                {
                    var m = it.m;
                    var dx = (it.lx + shiftX) - m.bb.minCorner[0];
                    var dy = (it.ly + shiftY) - m.bb.minCorner[1];
                    var dz = -m.bb.minCorner[2];

                    opTransform(context, id + ("pack_" ~ opIdx), {
                        "bodies" : m.transformQ,
                        "transform" : transform(vector(dx, dy, dz))
                    });
                    opIdx += 1;

                    // Merge-on-write plate & optional keep_bed_xy metadata onto primary bodies
                    var patch = {};
                    if (numPlates > 1)
                    {
                        patch["plate"] = toString(pNum);
                    }
                    if (definition.preserveBedXY == true)
                    {
                        patch["keep_bed_xy"] = "1";
                        patch["plate_origin_x"] = toString(roundToPrecision(plateCenterX / millimeter, 4));
                        patch["plate_origin_y"] = "0";
                    }
                    if (size(patch) > 0)
                    {
                        var tagTargets = (size(groups[m.gIdx].primaryBodies) > 0)
                            ? qUnion(groups[m.gIdx].primaryBodies)
                            : m.groundQ;
                        mergeAndSetOrcaConfig(context, tagTargets, patch);
                    }

                    pMetrics = append(pMetrics, m);
                }
                platePlacements[pNum] = pMetrics;
            }
        }
        else
        {
            // autoPack == false (or single group): keep relative XY centered on Plate 1,
            // and ground EACH rigid group INDEPENDENTLY to Z = 0 based on printable normal_part Z!
            var allGroundQs = [];
            for (var m in groupMetrics)
            {
                allGroundQs = append(allGroundQs, m.groundQ);
            }
            var combinedBB = evBox3d(context, { "topology" : qUnion(allGroundQs), "tight" : true });
            var cx = (combinedBB.minCorner[0] + combinedBB.maxCorner[0]) / 2;
            var cy = (combinedBB.minCorner[1] + combinedBB.maxCorner[1]) / 2;

            for (var idx = 0; idx < size(groupMetrics); idx += 1)
            {
                var m = groupMetrics[idx];
                var dz = -m.bb.minCorner[2];
                opTransform(context, id + ("groundGrp_" ~ idx), {
                    "bodies" : m.transformQ,
                    "transform" : transform(vector(-cx, -cy, dz))
                });

                if (definition.preserveBedXY == true)
                {
                    var tagTargets = (size(groups[m.gIdx].primaryBodies) > 0)
                        ? qUnion(groups[m.gIdx].primaryBodies)
                        : m.groundQ;
                    mergeAndSetOrcaConfig(context, tagTargets, {
                        "keep_bed_xy" : "1",
                        "plate_origin_x" : "0",
                        "plate_origin_y" : "0"
                    });
                }
            }
            platePlacements[1] = groupMetrics;
        }

        // =====================================================================
        // 5. VALIDATE BED XY & MAX Z HEIGHT PER PLATE (reportFeatureWarning ON OVERFLOW)
        // =====================================================================
        var anyOverflowXY = false;
        var anyOverflowZ = false;
        var maxUsedZ = 0 * millimeter;
        var overflowNotes = [];
        var plate1UsedX = 0;
        var plate1UsedY = 0;

        for (var pNum = 1; pNum <= numPlates; pNum += 1)
        {
            var pMs = platePlacements[pNum];
            if (pMs == undefined || size(pMs) == 0)
            {
                continue;
            }
            var pQs = [];
            for (var m in pMs)
            {
                pQs = append(pQs, m.groundQ);
            }
            var pBB = evBox3d(context, { "topology" : qUnion(pQs), "tight" : true });
            var plateCX = (pNum - 1) * plateSpacingX;
            var usedX = roundToPrecision((pBB.maxCorner[0] - pBB.minCorner[0]) / millimeter, 1);
            var usedY = roundToPrecision((pBB.maxCorner[1] - pBB.minCorner[1]) / millimeter, 1);
            var usedZ = pBB.maxCorner[2] - min(0 * millimeter, pBB.minCorner[2]);
            if (usedZ > maxUsedZ)
            {
                maxUsedZ = usedZ;
            }
            if (pNum == 1)
            {
                plate1UsedX = usedX;
                plate1UsedY = usedY;
            }

            var fitsXY = (pBB.maxCorner[0] <= plateCX + bedW / 2 + 0.05 * millimeter) &&
                         (pBB.minCorner[0] >= plateCX - bedW / 2 - 0.05 * millimeter) &&
                         (pBB.maxCorner[1] <= bedD / 2 + 0.05 * millimeter) &&
                         (pBB.minCorner[1] >= -bedD / 2 - 0.05 * millimeter);
            var fitsZ = (pBB.maxCorner[2] <= bedH + 0.05 * millimeter);

            if (!fitsXY)
            {
                anyOverflowXY = true;
                overflowNotes = append(overflowNotes, "Plate " ~ pNum ~ " exceeds XY bed (" ~ usedX ~ " x " ~ usedY ~ " mm)");
            }
            if (!fitsZ)
            {
                anyOverflowZ = true;
                overflowNotes = append(overflowNotes, "Plate " ~ pNum ~ " exceeds max Z height (" ~ roundToPrecision(pBB.maxCorner[2] / millimeter, 1) ~ " > " ~ roundToPrecision(bedH / millimeter, 1) ~ " mm)");
            }
        }

        var maxZMm = roundToPrecision(maxUsedZ / millimeter, 1);
        if (anyOverflowXY || anyOverflowZ)
        {
            var warnMsg = "EXCEEDS BUILD VOLUME (" ~ size(groups) ~ " group(s), " ~ numPlates ~ " plate(s)): ";
            for (var nIdx = 0; nIdx < size(overflowNotes); nIdx += 1)
            {
                warnMsg = warnMsg ~ ((nIdx > 0) ? "; " : "") ~ overflowNotes[nIdx];
            }
            reportFeatureWarning(context, id, warnMsg);
        }
        else if (numPlates == 1)
        {
            reportFeatureInfo(
                context,
                id,
                "Fits bed (" ~ size(groups) ~ " group(s), 1 plate) - " ~ plate1UsedX ~ " x " ~ plate1UsedY ~ " x " ~ maxZMm ~ " mm"
            );
        }
        else
        {
            reportFeatureInfo(
                context,
                id,
                "Auto-packed " ~ size(groups) ~ " group(s) across " ~ numPlates ~ " plates (max Z " ~ maxZMm ~ " mm)"
            );
        }

        // =====================================================================
        // 6. NON-EXPORTED NUMBERED WIRE BUILD PLATE OUTLINES
        // =====================================================================
        if (definition.showBedOutline == true)
        {
            var hx = bedW / 2;
            var hy = bedD / 2;
            var tick = 8 * millimeter;
            var allWires = [];

            for (var pNum = 1; pNum <= numPlates; pNum += 1)
            {
                var cx = (pNum - 1) * plateSpacingX;
                var oId = (pNum == 1) ? (id + "bedOutline") : (id + ("bedOutline_" ~ pNum));
                var tId = (pNum == 1) ? (id + "bedFrontTick") : (id + ("bedFrontTick_" ~ pNum));

                opPolyline(context, oId, {
                    "points" : [
                        vector(cx - hx, -hy, 0 * millimeter),
                        vector(cx + hx, -hy, 0 * millimeter),
                        vector(cx + hx, hy, 0 * millimeter),
                        vector(cx - hx, hy, 0 * millimeter),
                        vector(cx - hx, -hy, 0 * millimeter)
                    ]
                });
                opPolyline(context, tId, {
                    "points" : [
                        vector(cx - tick, -hy, 0 * millimeter),
                        vector(cx, -hy - tick, 0 * millimeter),
                        vector(cx + tick, -hy, 0 * millimeter)
                    ]
                });
                allWires = append(allWires, qCreatedBy(oId, EntityType.BODY));
                allWires = append(allWires, qCreatedBy(tId, EntityType.BODY));

                if (numPlates > 1)
                {
                    var numWires = drawWireNumber(
                        context,
                        id + ("plateNum_" ~ pNum),
                        pNum,
                        cx,
                        -hy - tick - 12 * millimeter,
                        10 * millimeter
                    );
                    for (var nw in numWires)
                    {
                        allWires = append(allWires, nw);
                    }
                }
            }

            if (size(allWires) > 0)
            {
                setProperty(context, {
                    "entities" : qUnion(allWires),
                    "propertyType" : PropertyType.APPEARANCE,
                    "value" : color(0.25, 0.65, 0.95, 1.0)
                });
            }
        }
    });
