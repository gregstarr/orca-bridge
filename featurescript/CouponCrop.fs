FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * CouponCrop (v2.0 — Fast Single-Crop & Print Test Coupon Generator)
 * Crops a small bounding box (world-aligned or oriented to a picked Mate Connector)
 * around any mating feature (bore, nut pocket, snap clip, dovetail), patterns the
 * small coupon into 3 stepped tolerance copies (-step, 0, +step) laid out flat on
 * Z = 0 beside your part, offsets the selected tolerance faces with failure warnings,
 * cuts debossed clearance labels plus batched 1/2/3 tactile front-edge tick notches,
 * names coupons deterministically, and optionally tags the kept original source part
 * with `exclude="1"` for one-click coupon-only export.
 */

const CROP_SIZE_BOUNDS = {
    (millimeter) : [6.0, 24.0, 150.0]
} as LengthBoundSpec;

const CROP_Z_BOUNDS = {
    (millimeter) : [2.0, 12.0, 150.0]
} as LengthBoundSpec;

const TOL_STEP_BOUNDS = {
    (millimeter) : [0.01, 0.05, 1.0]
} as LengthBoundSpec;

const COUPON_GAP_BOUNDS = {
    (millimeter) : [2.0, 6.0, 50.0]
} as LengthBoundSpec;

/**
 * Merge-on-write patch into `orca_config` on target bodies without clobbering existing keys.
 */
function mergeAndSetOrcaConfig(context is Context, bodyQ is Query, patch is map)
{
    var bodies = evaluateQuery(context, bodyQ);
    for (var b in bodies)
    {
        var merged = {};
        var existing = getAttributes(context, {
            "entities" : b,
            "name" : "orca_config"
        });
        for (var attr in existing)
        {
            if (attr is map)
            {
                for (var entry in attr)
                {
                    merged[entry.key] = entry.value;
                }
            }
        }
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

/**
 * Create a solid box centered on `cs.origin` aligned to `cs` axes (for Mate Connector orientation).
 */
function createCenteredBoxInCS(context is Context, id is Id, cs is CoordSystem, hx is ValueWithUnits, hy is ValueWithUnits, hz is ValueWithUnits) returns Query
{
    var skId = id + "sk";
    var basePlane = plane(cs.origin - cs.zAxis * hz, cs.zAxis, cs.xAxis);
    var sk = newSketchOnPlane(context, skId, {
        "sketchPlane" : basePlane
    });
    skRectangle(sk, "rect", {
        "firstCorner" : vector(-hx, -hy),
        "secondCorner" : vector(hx, hy)
    });
    skSolve(sk);

    var extId = id + "ext";
    opExtrude(context, extId, {
        "entities" : qSketchRegion(skId),
        "direction" : cs.zAxis,
        "endBound" : BoundingType.BLIND,
        "endDepth" : hz * 2
    });
    opDeleteBodies(context, id + "skDel", {
        "entities" : qCreatedBy(skId, EntityType.BODY)
    });
    return qCreatedBy(extId, EntityType.BODY);
}

/**
 * Format signed millimeter offset cleanly with at least 2 decimal places (e.g. "-0.05", "0.00", "+0.05").
 */
function formatSignedMm(val is number) returns string
{
    var rounded3 = roundToPrecision(val, 3);
    if (abs(rounded3) < 1e-6)
    {
        return "0.00";
    }
    var sign = (rounded3 < 0) ? "-" : "+";
    var mag = abs(rounded3);
    var intPart = floor(mag + 1e-9);
    var frac1000 = round((mag - intPart) * 1000);
    if (frac1000 >= 1000)
    {
        intPart += 1;
        frac1000 = 0;
    }
    var fracStr = "";
    if (frac1000 % 10 == 0)
    {
        var frac100 = round(frac1000 / 10);
        fracStr = (frac100 < 10) ? ("0" ~ toString(frac100)) : toString(frac100);
    }
    else
    {
        if (frac1000 < 10)
        {
            fracStr = "00" ~ toString(frac1000);
        }
        else if (frac1000 < 100)
        {
            fracStr = "0" ~ toString(frac1000);
        }
        else
        {
            fracStr = toString(frac1000);
        }
    }
    return sign ~ toString(intPart) ~ "." ~ fracStr;
}

annotation { "Feature Type Name" : "Coupon Crop & Print" }
export const couponCrop = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Source part", "Filter" : EntityType.BODY && BodyType.SOLID, "MaxNumberOfPicks" : 1 }
        definition.sourcePart is Query;

        annotation { "Name" : "Crop center (vertex, face, or mate connector)", "Filter" : EntityType.VERTEX || EntityType.FACE || BodyType.MATE_CONNECTOR, "MaxNumberOfPicks" : 1 }
        definition.cropCenter is Query;

        annotation { "Name" : "Mating faces to step tolerance", "Filter" : EntityType.FACE }
        definition.toleranceFaces is Query;

        annotation { "Name" : "Crop width (X)" }
        isLength(definition.sizeX, CROP_SIZE_BOUNDS);

        annotation { "Name" : "Crop depth (Y)" }
        isLength(definition.sizeY, CROP_SIZE_BOUNDS);

        annotation { "Name" : "Crop height (Z)" }
        isLength(definition.sizeZ, CROP_Z_BOUNDS);

        annotation { "Name" : "Tolerance step (+/-)" }
        isLength(definition.toleranceStep, TOL_STEP_BOUNDS);

        annotation { "Name" : "Coupon spacing" }
        isLength(definition.couponSpacing, COUPON_GAP_BOUNDS);

        annotation { "Name" : "Keep original source part", "Default" : true }
        definition.keepOriginal is boolean;
        if (definition.keepOriginal)
        {
            annotation { "Name" : "Exclude original source part from export", "Default" : false }
            definition.excludeOriginal is boolean;
        }

        annotation { "Name" : "Deboss tolerance labels on top", "Default" : true }
        definition.embossLabels is boolean;
    }
    {
        if (isQueryEmpty(context, definition.sourcePart))
        {
            throw regenError("Select a solid source part to crop.", ["sourcePart"]);
        }
        if (isQueryEmpty(context, definition.cropCenter))
        {
            throw regenError("Select a crop center vertex, face, or mate connector.", ["cropCenter"]);
        }

        // Resolve crop frame: Mate Connector preserves full 3D orientation; vertex/face uses world axes
        var cropCS = WORLD_COORD_SYSTEM;
        var isMateConnector = false;
        try silent
        {
            cropCS = evMateConnector(context, { "mateConnector" : definition.cropCenter });
            isMateConnector = true;
        }
        var center = cropCS.origin;
        if (!isMateConnector)
        {
            var centerBB = evBox3d(context, { "topology" : definition.cropCenter, "tight" : true });
            center = (centerBB.minCorner + centerBB.maxCorner) / 2;
        }

        var srcBB = evBox3d(context, { "topology" : definition.sourcePart, "tight" : true });
        var hasTolFaces = !isQueryEmpty(context, definition.toleranceFaces);
        if (!hasTolFaces)
        {
            reportFeatureWarning(context, id, "No tolerance faces selected - all 3 coupons will be identical nominal copies.");
        }

        // Tag tolerance faces so they propagate cleanly through single crop + opPattern
        if (hasTolFaces)
        {
            setAttribute(context, {
                "entities" : definition.toleranceFaces,
                "name" : "__coupon_tol_face",
                "attribute" : true
            });
        }

        var hx = definition.sizeX / 2;
        var hy = definition.sizeY / 2;
        var hz = definition.sizeZ / 2;

        // 1. Crop sourcePart ONCE (3x fewer full-body booleans than cropping per variant)
        var baseCopyId = id + "baseCopy";
        opPattern(context, baseCopyId, {
            "entities" : definition.sourcePart,
            "transforms" : [identityTransform()],
            "instanceNames" : ["coupon_base"]
        });
        var copiedPart = qCreatedBy(baseCopyId, EntityType.BODY);

        var cropBoxId = id + "cropBox";
        var cropBox = qNothing();
        if (isMateConnector)
        {
            cropBox = createCenteredBoxInCS(context, cropBoxId, cropCS, hx, hy, hz);
        }
        else
        {
            fCuboid(context, cropBoxId, {
                "corner1" : center - vector(hx, hy, hz),
                "corner2" : center + vector(hx, hy, hz)
            });
            cropBox = qCreatedBy(cropBoxId, EntityType.BODY);
        }

        var intersectOk = false;
        try silent
        {
            opBoolean(context, id + "intersectBase", {
                "tools" : qUnion([copiedPart, cropBox]),
                "operationType" : BooleanOperationType.INTERSECTION
            });
            intersectOk = true;
        }

        var baseCoupon = qBodyType(qUnion([copiedPart, cropBox]), BodyType.SOLID);
        if (!intersectOk || isQueryEmpty(context, baseCoupon))
        {
            // Clean up any leftover bodies and temporary attributes before throwing
            var leftover = qUnion([copiedPart, cropBox]);
            if (!isQueryEmpty(context, leftover))
            {
                try silent
                {
                    opDeleteBodies(context, id + "failClean", { "entities" : leftover });
                }
            }
            if (hasTolFaces)
            {
                setAttribute(context, {
                    "entities" : definition.toleranceFaces,
                    "name" : "__coupon_tol_face",
                    "attribute" : undefined
                });
            }
            throw regenError("Crop box does not intersect the source part. Adjust crop center or crop dimensions.", ["cropCenter"]);
        }

        // If a Mate Connector was picked, align the cropped coupon to world XYZ (+Z up)
        if (isMateConnector)
        {
            opTransform(context, id + "alignMate", {
                "bodies" : baseCoupon,
                "transform" : fromWorld(cropCS)
            });
        }

        // Pattern the small cropped coupon twice (before applying offsets) so all 3 start nominal
        var dup1Id = id + "dupCoupon_1";
        opPattern(context, dup1Id, {
            "entities" : baseCoupon,
            "transforms" : [identityTransform()],
            "instanceNames" : ["c1"]
        });
        var dup2Id = id + "dupCoupon_2";
        opPattern(context, dup2Id, {
            "entities" : baseCoupon,
            "transforms" : [identityTransform()],
            "instanceNames" : ["c2"]
        });

        var couponBodies = [
            baseCoupon,
            qBodyType(qCreatedBy(dup1Id, EntityType.BODY), BodyType.SOLID),
            qBodyType(qCreatedBy(dup2Id, EntityType.BODY), BodyType.SOLID)
        ];

        var placeStartX = definition.keepOriginal
            ? (srcBB.maxCorner[0] + 15 * millimeter)
            : srcBB.minCorner[0];
        var placeY = srcBB.minCorner[1];

        var multipliers = [-1, 0, 1];
        var stepMm = definition.toleranceStep / millimeter;
        var labels = [
            formatSignedMm(-stepMm),
            formatSignedMm(0),
            formatSignedMm(stepMm)
        ];
        var createdCoupons = [];
        var failedOffsets = [];
        var curPlaceX = placeStartX;

        for (var idx = 0; idx < 3; idx += 1)
        {
            var mult = multipliers[idx];
            var couponBody = couponBodies[idx];
            if (isQueryEmpty(context, couponBody))
            {
                continue;
            }

            // 2. Apply stepped tolerance offset to propagated mating faces & track failures
            if (hasTolFaces && mult != 0)
            {
                var targetFaces = qHasAttribute(
                    qOwnedByBody(couponBody, EntityType.FACE),
                    "__coupon_tol_face"
                );
                if (isQueryEmpty(context, targetFaces))
                {
                    failedOffsets = append(failedOffsets, labels[idx] ~ " mm (selected face outside crop box)");
                }
                else
                {
                    // Negative offset pushes face inward -> increases clearance; positive -> tighter
                    var offsetDist = -mult * definition.toleranceStep;
                    var offsetOk = false;
                    try silent
                    {
                        opOffsetFace(context, id + ("offset_" ~ idx), {
                            "moveFaces" : targetFaces,
                            "offsetDistance" : offsetDist
                        });
                        offsetOk = true;
                    }
                    if (!offsetOk)
                    {
                        failedOffsets = append(failedOffsets, labels[idx] ~ " mm (opOffsetFace failed)");
                    }
                }
            }

            // 3. Place coupon flat on Z = 0 side-by-side with exact couponSpacing
            var cbb = evBox3d(context, { "topology" : couponBody, "tight" : true });
            var couponW = cbb.maxCorner[0] - cbb.minCorner[0];
            var dx = curPlaceX - cbb.minCorner[0];
            var dy = placeY - cbb.minCorner[1];
            var dz = -cbb.minCorner[2];
            opTransform(context, id + ("place_" ~ idx), {
                "bodies" : couponBody,
                "transform" : transform(vector(dx, dy, dz))
            });
            curPlaceX = curPlaceX + couponW + definition.couponSpacing;

            var placedBB = evBox3d(context, { "topology" : couponBody, "tight" : true });

            // 4. Batched tactile front-edge notches (1 = -step, 2 = 0, 3 = +step) with guaranteed cleanup
            var notchCount = idx + 1;
            var notchW = 1.0 * millimeter;
            var notchD = 0.8 * millimeter;
            var notchH = min(2.0 * millimeter, (placedBB.maxCorner[2] - placedBB.minCorner[2]) * 0.4);
            var notchTools = [];
            for (var n = 0; n < notchCount; n += 1)
            {
                var nx = placedBB.minCorner[0] + 2.0 * millimeter + n * 2.2 * millimeter;
                if (nx + notchW < placedBB.maxCorner[0] - 1.0 * millimeter && notchH > 0.2 * millimeter)
                {
                    var nId = id + ("notch_" ~ idx ~ "_" ~ n);
                    try silent
                    {
                        fCuboid(context, nId, {
                            "corner1" : vector(nx, placedBB.minCorner[1] - 0.2 * millimeter, 0 * millimeter),
                            "corner2" : vector(nx + notchW, placedBB.minCorner[1] + notchD, notchH)
                        });
                        notchTools = append(notchTools, qCreatedBy(nId, EntityType.BODY));
                    }
                }
            }
            if (size(notchTools) > 0)
            {
                var notchUnion = qUnion(notchTools);
                try silent
                {
                    opBoolean(context, id + ("cutNotches_" ~ idx), {
                        "targets" : couponBody,
                        "tools" : notchUnion,
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });
                }
                if (!isQueryEmpty(context, notchUnion))
                {
                    try silent
                    {
                        opDeleteBodies(context, id + ("notchClean_" ~ idx), {
                            "entities" : notchUnion
                        });
                    }
                }
            }

            // 5. Optional debossed text label on top plane (-step / 0.00 / +step) with guaranteed sketch & tool cleanup
            if (definition.embossLabels)
            {
                var skId = id + ("labelSk_" ~ idx);
                var extId = id + ("labelExt_" ~ idx);
                try silent
                {
                    var topZ = placedBB.maxCorner[2];
                    var sk = newSketchOnPlane(context, skId, {
                        "sketchPlane" : plane(vector(0 * millimeter, 0 * millimeter, topZ), vector(0, 0, 1))
                    });
                    var textH = min(3.5 * millimeter, (placedBB.maxCorner[1] - placedBB.minCorner[1]) * 0.22);
                    var tx0 = placedBB.minCorner[0] + 1.5 * millimeter;
                    var ty0 = placedBB.minCorner[1] + 1.2 * millimeter;
                    skText(sk, "lbl", {
                        "text" : labels[idx],
                        "fontName" : "OpenSans-Regular.ttf",
                        "firstCorner" : vector(tx0, ty0),
                        "secondCorner" : vector(tx0 + textH * 3.0, ty0 + textH)
                    });
                    skSolve(sk);

                    opExtrude(context, extId, {
                        "entities" : qSketchRegion(skId),
                        "direction" : vector(0, 0, -1),
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : 0.4 * millimeter
                    });
                    opBoolean(context, id + ("labelCut_" ~ idx), {
                        "targets" : couponBody,
                        "tools" : qCreatedBy(extId, EntityType.BODY),
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });
                }
                // Unconditionally clean up sketch wires and any leftover extruded text tools outside try
                var skWires = qCreatedBy(skId, EntityType.BODY);
                if (!isQueryEmpty(context, skWires))
                {
                    try silent
                    {
                        opDeleteBodies(context, id + ("labelSkDel_" ~ idx), {
                            "entities" : skWires
                        });
                    }
                }
                var leftoverExt = qCreatedBy(extId, EntityType.BODY);
                if (!isQueryEmpty(context, leftoverExt))
                {
                    try silent
                    {
                        opDeleteBodies(context, id + ("labelExtClean_" ~ idx), {
                            "entities" : leftoverExt
                        });
                    }
                }
            }

            // Strip temporary face tag from finished coupon
            try silent
            {
                setAttribute(context, {
                    "entities" : qOwnedByBody(couponBody, EntityType.FACE),
                    "name" : "__coupon_tol_face",
                    "attribute" : undefined
                });
            }

            // Deterministic coupon naming (e.g., Coupon_-0.05, Coupon_0.00, Coupon_+0.05)
            setProperty(context, {
                "entities" : couponBody,
                "propertyType" : PropertyType.NAME,
                "value" : "Coupon_" ~ labels[idx]
            });

            createdCoupons = append(createdCoupons, couponBody);
        }

        // Clean up temporary face attribute on original part
        if (hasTolFaces)
        {
            setAttribute(context, {
                "entities" : definition.toleranceFaces,
                "name" : "__coupon_tol_face",
                "attribute" : undefined
            });
        }

        if (!definition.keepOriginal)
        {
            opDeleteBodies(context, id + "deleteSource", {
                "entities" : definition.sourcePart
            });
        }
        else if (definition.excludeOriginal == true)
        {
            mergeAndSetOrcaConfig(context, definition.sourcePart, { "exclude" : "1" });
        }

        if (size(failedOffsets) > 0)
        {
            var errText = "";
            for (var fI = 0; fI < size(failedOffsets); fI += 1)
            {
                errText = errText ~ ((fI > 0) ? "; " : "") ~ failedOffsets[fI];
            }
            reportFeatureWarning(context, id, "Tolerance offset skipped/failed on: " ~ errText ~ ". Affected coupon(s) remain at nominal size.");
        }

        reportFeatureInfo(
            context,
            id,
            "Generated " ~ size(createdCoupons) ~ " test coupons (" ~ labels[0] ~ ", " ~ labels[1] ~ ", " ~ labels[2] ~ " mm)"
        );
    });
