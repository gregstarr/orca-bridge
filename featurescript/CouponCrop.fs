FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * CouponCrop (Layer 1 "Crop & Print" Test Coupon Generator)
 * Crops a small bounding box around any mating feature (bore, nut pocket, snap clip,
 * dovetail), generates 3 stepped tolerance copies (-step, 0, +step) laid out flat on
 * Z = 0 beside your part, offsets the selected tolerance faces on each variant, and
 * cuts embossed clearance labels (plus tactile 1/2/3 front-edge tick notches).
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

        annotation { "Name" : "Emboss tolerance labels on top", "Default" : true }
        definition.embossLabels is boolean;
    }
    {
        var centerBB = evBox3d(context, { "topology" : definition.cropCenter, "tight" : true });
        var center = (centerBB.minCorner + centerBB.maxCorner) / 2;

        var srcBB = evBox3d(context, { "topology" : definition.sourcePart, "tight" : true });
        var hasTolFaces = !isQueryEmpty(context, definition.toleranceFaces);

        // Tag tolerance faces so they propagate cleanly through opPattern + opBoolean(INTERSECTION)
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

        var placeStartX = definition.keepOriginal
            ? (srcBB.maxCorner[0] + 15 * millimeter)
            : srcBB.minCorner[0];
        var placeY = srcBB.minCorner[1];

        var multipliers = [-1, 0, 1];
        var stepMm = roundToPrecision(definition.toleranceStep / millimeter, 3);
        var labels = ["-" ~ stepMm, "0", "+" ~ stepMm];
        var createdCoupons = [];

        for (var idx = 0; idx < 3; idx += 1)
        {
            var mult = multipliers[idx];

            // 1. Copy the source part and intersect with centered crop box
            var copyId = id + ("copy" ~ idx);
            opPattern(context, copyId, {
                "entities" : definition.sourcePart,
                "transforms" : [identityTransform()],
                "instanceNames" : ["coupon_" ~ idx]
            });
            var copiedPart = qCreatedBy(copyId, EntityType.BODY);

            var boxId = id + ("cropBox" ~ idx);
            fCuboid(context, boxId, {
                "corner1" : center - vector(hx, hy, hz),
                "corner2" : center + vector(hx, hy, hz)
            });
            var cropBox = qCreatedBy(boxId, EntityType.BODY);

            opBoolean(context, id + ("intersect" ~ idx), {
                "tools" : qUnion([copiedPart, cropBox]),
                "operationType" : BooleanOperationType.INTERSECTION
            });

            var couponBody = qBodyType(qUnion([copiedPart, cropBox]), BodyType.SOLID);
            if (isQueryEmpty(context, couponBody))
            {
                continue;
            }

            // 2. Apply stepped tolerance offset to propagated mating faces
            if (hasTolFaces && mult != 0)
            {
                var targetFaces = qHasAttribute(
                    qOwnedByBody(couponBody, EntityType.FACE),
                    "__coupon_tol_face"
                );
                if (!isQueryEmpty(context, targetFaces))
                {
                    // Negative offset pushes face inward -> increases clearance; positive -> tighter
                    var offsetDist = -mult * definition.toleranceStep;
                    try silent
                    {
                        opOffsetFace(context, id + ("offset" ~ idx), {
                            "moveFaces" : targetFaces,
                            "offsetDistance" : offsetDist
                        });
                    }
                }
            }

            // 3. Place coupon flat on Z = 0 side-by-side
            var cbb = evBox3d(context, { "topology" : couponBody, "tight" : true });
            var targetX = placeStartX + idx * (definition.sizeX + definition.couponSpacing);
            var dx = targetX - cbb.minCorner[0];
            var dy = placeY - cbb.minCorner[1];
            var dz = -cbb.minCorner[2];
            opTransform(context, id + ("place" ~ idx), {
                "bodies" : couponBody,
                "transform" : transform(vector(dx, dy, dz))
            });

            var placedBB = evBox3d(context, { "topology" : couponBody, "tight" : true });

            // 4. Tactile front-edge notches (1 = -step, 2 = 0, 3 = +step) so variants are unmistakable
            var notchCount = idx + 1;
            var notchW = 1.0 * millimeter;
            var notchD = 0.8 * millimeter;
            var notchH = min(2.0 * millimeter, (placedBB.maxCorner[2] - placedBB.minCorner[2]) * 0.4);
            for (var n = 0; n < notchCount; n += 1)
            {
                var nx = placedBB.minCorner[0] + 2.0 * millimeter + n * 2.2 * millimeter;
                if (nx + notchW < placedBB.maxCorner[0] - 1.0 * millimeter)
                {
                    try silent
                    {
                        var nId = id + ("notch_" ~ idx ~ "_" ~ n);
                        fCuboid(context, nId, {
                            "corner1" : vector(nx, placedBB.minCorner[1] - 0.2 * millimeter, 0 * millimeter),
                            "corner2" : vector(nx + notchW, placedBB.minCorner[1] + notchD, notchH)
                        });
                        opBoolean(context, id + ("cutNotch_" ~ idx ~ "_" ~ n), {
                            "targets" : couponBody,
                            "tools" : qCreatedBy(nId, EntityType.BODY),
                            "operationType" : BooleanOperationType.SUBTRACTION,
                            "keepTools" : false
                        });
                    }
                }
            }

            // 5. Optional debossed text label on top plane (-step / 0 / +step)
            if (definition.embossLabels)
            {
                try silent
                {
                    var topZ = placedBB.maxCorner[2];
                    var skId = id + ("labelSk" ~ idx);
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

                    var extId = id + ("labelExt" ~ idx);
                    opExtrude(context, extId, {
                        "entities" : qSketchRegion(skId),
                        "direction" : vector(0, 0, -1),
                        "endBound" : BoundingType.BLIND,
                        "endDepth" : 0.4 * millimeter
                    });
                    opBoolean(context, id + ("labelCut" ~ idx), {
                        "targets" : couponBody,
                        "tools" : qCreatedBy(extId, EntityType.BODY),
                        "operationType" : BooleanOperationType.SUBTRACTION,
                        "keepTools" : false
                    });
                    opDeleteBodies(context, id + ("labelSkDel" ~ idx), {
                        "entities" : qCreatedBy(skId, EntityType.BODY)
                    });
                }
            }

            // Strip temporary face tag from finished coupon
            try silent
            {
                removeAttributes(context, {
                    "entities" : qOwnedByBody(couponBody, EntityType.FACE),
                    "name" : "__coupon_tol_face"
                });
            }

            createdCoupons = append(createdCoupons, couponBody);
        }

        // Clean up temporary face attribute on original part
        if (hasTolFaces)
        {
            removeAttributes(context, {
                "entities" : definition.toleranceFaces,
                "name" : "__coupon_tol_face"
            });
        }

        if (!definition.keepOriginal)
        {
            opDeleteBodies(context, id + "deleteSource", {
                "entities" : definition.sourcePart
            });
        }

        reportFeatureInfo(
            context,
            id,
            "Generated " ~ size(createdCoupons) ~ " test coupons (" ~ labels[0] ~ ", " ~ labels[1] ~ ", " ~ labels[2] ~ " mm)"
        );
    });
