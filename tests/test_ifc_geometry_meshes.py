"""Mesh prefetch and point-to-surface distance on IFCGeometryExtractor.

Each test builds real extruded boxes in an IFC4 millimetre model, so the
tessellation, world coordinates and unit scaling are ifcopenshell's own.
"""

import pytest

pytest.importorskip("scipy")

from bimguard_core.ifc_reader.ifc_geometry import IFCGeometryExtractor  # noqa: E402

from tests.ifc_factory import Building, ifcopenshell  # noqa: E402


def _model(boxes: list[tuple[float, float, float, float, float, float]]):
    """Return (file, walls): one IfcWall per (x, y, z, dx, dy, dz) box, in mm."""
    site = Building("Meshes")
    walls = [site.element("IfcWall", f"Wall {number}") for number, _ in enumerate(boxes)]
    for wall, box in zip(walls, boxes):
        site.place(wall, site.block(box[:3], box[3:]))
    return site.model, walls


@pytest.mark.skip(reason="Waiting for spec 01")
def test_point_distance_is_exact_opposite_the_middle_of_a_large_face():
    # A 10 m long face has vertices only at its ends; a point 300 mm off its
    # middle is 5 m from every vertex but 300 mm from the surface.
    f, [wall] = _model([(0.0, 0.0, 0.0, 10000.0, 200.0, 3000.0)])
    ex = IFCGeometryExtractor(f)

    assert ex.distance_from_point_mm(wall, (5000.0, 500.0, 1500.0)) == pytest.approx(300.0, abs=0.5)


def test_point_distance_without_geometry_is_none():
    f, [wall] = _model([(0.0, 0.0, 0.0, 1000.0, 200.0, 3000.0)])
    ex = IFCGeometryExtractor(f)

    assert ex.distance_from_point_mm(wall, None) is None
    assert ex.distance_from_point_mm(f.createIfcWall(ifcopenshell.guid.new()), (0.0, 0.0, 0.0)) is None


@pytest.mark.skip(reason="Waiting for spec 01")
def test_prefetched_meshes_answer_boxes_and_distances_like_sequential_tessellation():
    boxes = [(i * 2000.0, 0.0, 0.0, 1000.0, 200.0, 3000.0) for i in range(20)]
    f, walls = _model(boxes)
    sequential = IFCGeometryExtractor(f)
    prefetched = IFCGeometryExtractor(f)

    assert prefetched.prefetch_meshes(walls) == 20
    assert prefetched._shape_cache == {}  # served from meshes, never re-tessellated
    for wall in walls:
        assert prefetched.get_bounding_box(wall) == pytest.approx(sequential.get_bounding_box(wall))
    assert prefetched.calculate_shortest_distance(walls[0], walls[1]) == pytest.approx(1000.0, abs=0.5)
    assert prefetched._shape_cache == {}
