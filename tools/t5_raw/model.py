"""Closed-side validation of an electrostatic FEMM model against the public brief."""
from __future__ import annotations

import math
import re

from tools.reference_grids import inputs  # installs the local FEMM geometry helpers
from tools.t2_raw.verifier import _key_values, _num, _sections
from run_variant import dome_down
import geomodel as gm


TOL = .002  # accommodates FEMM/Lua coordinate round-tripping, in mm


def _on_contours(contours, edges):
    expected = [(oid, s) for oid, sides in contours.items() for s in sides]
    coverage = [[] for _ in expected]
    for oid, edge, midpoint in edges:
        for i, (expected_oid, side) in enumerate(expected):
            if oid != expected_oid or type(edge) is not type(side):
                continue
            if isinstance(side, gm.Line):
                dx, dy = side.b[0]-side.a[0], side.b[1]-side.a[1]
                size = dx*dx + dy*dy
                def position(p):
                    return ((p[0]-side.a[0])*dx + (p[1]-side.a[1])*dy) / size
                length = math.sqrt(size)
            else:
                if gm.dist(edge.c, side.c) > TOL or abs(edge.r-side.r) > TOL:
                    continue
                orientation = 1 if side.sweep > 0 else -1
                def position(p):
                    angle = math.atan2(p[1]-side.c[1], p[0]-side.c[0])
                    delta = ((angle-side.start)*orientation + 1e-8) % (2*math.pi) - 1e-8
                    if delta > 2*math.pi-TOL/side.r:
                        delta -= 2*math.pi
                    return delta / abs(side.sweep)
                length = side.r * abs(side.sweep)
            lo, hi = sorted((position(edge.a), position(edge.b)))
            mid = position(midpoint)
            tol = TOL / length
            if (lo < -tol or hi > 1+tol or hi-lo < 1e-9
                    or not lo-tol <= mid <= hi+tol
                    or any(gm.point_seg_dist(p, side)[0] > TOL
                           for p in (edge.a, midpoint, edge.b))):
                continue
            coverage[i].append((lo, hi))
            break
        else:
            return False
    for (_, side), parts in zip(expected, coverage):
        tol = TOL / (gm.dist(side.a, side.b) if isinstance(side, gm.Line)
                     else side.r * abs(side.sweep))
        cursor = 0.
        for lo, hi in sorted(parts):
            if abs(lo-cursor) > tol:
                return False
            cursor = hi
        if abs(cursor-1) > tol:
            return False
    return True


def _arc(p, q, angle):
    half = math.radians(angle) / 2
    if not 0 < abs(half) < math.pi:
        raise ValueError("invalid arc")
    dx, dy = q[0]-p[0], q[1]-p[1]
    shift = .5 / math.tan(half)
    center = ((p[0]+q[0])/2-dy*shift, (p[1]+q[1])/2+dx*shift)
    return gm.Arc(center, gm.dist(p, center), math.atan2(p[1]-center[1], p[0]-center[0]), 2*half)


def _mid(edge):
    if isinstance(edge, gm.Line):
        return tuple((a+b)/2 for a, b in zip(edge.a, edge.b))
    a = edge.start + edge.sweep*.5
    return edge.c[0]+edge.r*math.cos(a), edge.c[1]+edge.r*math.sin(a)


def _close(x, y):
    return math.isclose(x, y, abs_tol=1e-8, rel_tol=1e-6)


def expected_contours(geometry, r, R):
    contours = gm.objects_contours(geometry)
    # Reconstructing a near-semicircle from rounded SVG endpoints changes the
    # center by more than the geometry tolerance. Check the analytical outline.
    contours["strip_conductor"] = dome_down(r, R)["contour"]
    return contours


def boundary_size_ok(actual, target, *, arc):
    # The specification gives an upper bound for the arc angle, not equality.
    if arc:
        return 0 < actual and (actual <= target or _close(actual, target))
    return _close(actual, target)


def model_conductor(fee, contours, level):
    """Return the uniquely identified +10kV conductor name, or raise ValueError."""
    text = fee.decode("utf-8")
    tags = _key_values(text)
    if not (tags.get("format") == "1" and tags.get("lengthunits") == "millimeters"
            and tags.get("problemtype") == "planar" and tags.get("coordinates") == "cartesian"
            and _close(_num(tags["depth"]), 1000)
            and abs(_num(tags["precision"])-1e-8) <= 1e-12 and _close(_num(tags["minangle"]), 30)):
        raise ValueError("problem parameters")

    def prop(block, key):
        m = re.search(rf'<{key}>\s*=\s*([^\r\n]+)', block, re.I)
        if not m:
            raise ValueError("missing FEMM property")
        return m[1].strip().strip('"')

    blocks = re.findall(r"<BeginBlock>(.*?)<EndBlock>", text, flags=re.S | re.I)
    conductors = re.findall(r"<BeginConductor>(.*?)<EndConductor>", text, flags=re.S | re.I)
    names = [prop(b, "ConductorName") for b in conductors]
    if len({n.casefold() for n in names}) != len(names):
        raise ValueError("duplicate conductor name")

    def voltage(i):
        if i == 0:
            return None
        if not 1 <= i <= len(conductors) or int(prop(conductors[i-1], "ConductorType")) != 1:
            raise ValueError("not a voltage conductor")
        return _num(prop(conductors[i-1], "Vc"))

    tables = dict(_sections(text))
    nodes = tables["numpoints"]
    points = [(_num(row[0]), _num(row[1])) for row in nodes]
    used = set()
    central = set()
    edges = []
    outlines = {oid: gm.bbox(c) for oid, c in contours.items()}
    edge_mm, arc_deg, air_mm = (.1, 1., 2.)
    scale = 2**(level-2)
    for arc, key in ((False, "numsegments"), (True, "numarcsegments")):
        for row in tables[key]:
            i, j = map(int, row[:2])
            if not (0 <= i < len(points) and 0 <= j < len(points) and i != j):
                raise ValueError("invalid edge")
            used.update((i, j))
            index = int(row[7 if arc else 6])
            v = voltage(index)
            if any(int(nodes[k][2]) or (int(nodes[k][4]) and voltage(int(nodes[k][4])) != v)
                   for k in (i, j)):
                raise ValueError("unexpected node condition")
            if int(row[4 if arc else 3]):
                raise ValueError("unexpected boundary property")
            p, q = points[i], points[j]
            if v is None:
                oid = "air_region"
            elif _close(v, 10000):
                central.add(index)
                oid = "strip_conductor"
            elif _close(v, 0):
                oid = "ground_plane_bottom" if p[1] < -19 else "ground_plane_top"
            else:
                raise ValueError("unexpected voltage")
            if v is not None:
                target = arc_deg if arc else edge_mm
                if not boundary_size_ok(_num(row[3 if arc else 2]), target/scale, arc=arc):
                    raise ValueError("wrong boundary mesh level")
            edge = _arc(p, q, _num(row[2])) if arc else gm.Line(p, q)
            edges.append((oid, edge, _mid(edge)))
    if len(central) != 1 or len(used) != len(points) or not _on_contours(contours, edges):
        raise ValueError("incorrect FEMM outline")
    conductor = names[next(iter(central))-1]
    if not re.fullmatch(r'[^"\\\x00-\x1f]{1,80}', conductor) or not conductor.isascii():
        raise ValueError("unsupported conductor name")

    electrodes = set(outlines) - {"air_region"}
    def locate(row):
        p = _num(row[0]), _num(row[1])
        return next((k for k in electrodes if gm.point_in_contour(p, contours[k])), None)
    holes, labels = tables["numholes"], tables["numblocklabels"]
    if len(holes) != 3 or {locate(row) for row in holes} != electrodes or len(labels) != 1:
        raise ValueError("wrong material regions")
    row = labels[0]
    i = int(row[2])
    if not (locate(row) is None and gm.point_in_contour((_num(row[0]), _num(row[1])), contours["air_region"])
            and _close(_num(row[3]), air_mm/scale) and 1 <= i <= len(blocks)
            and all(_close(_num(prop(blocks[i-1], k)), v) for k, v in (("ex", 1), ("ey", 1), ("qv", 0)))):
        raise ValueError("wrong air or mesh properties")
    return conductor


def submitted_geometry(raw, expected):
    if raw.get("units") != "mm" or not isinstance(raw.get("objects"), list):
        return False
    objects = raw["objects"]
    if len(objects) != len(expected) or {obj.get("id") for obj in objects} != expected.keys():
        return False
    for obj in objects:
        k = obj["id"]
        if obj.get("type") != ("path" if k == "strip_conductor" else "rect"):
            return False
    contours = gm.objects_contours(raw)
    return _on_contours(expected, [(key, seg, _mid(seg)) for key, contour in contours.items() for seg in contour])
