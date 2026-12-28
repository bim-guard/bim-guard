"""Small IFC models for tests: one building, one storey, millimetres."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import numpy as np
import pytest

ifcopenshell = pytest.importorskip("ifcopenshell")

from ifcopenshell.api import run as api  # noqa: E402

Point = tuple[float, float, float]


def triangle_shape(model, body, triangles: Iterable[Iterable[Point]]):
    """A body shape made of triangles, given in millimetres."""
    corners = [tuple(map(float, point)) for triangle in triangles for point in triangle]
    faces = [(first, first + 1, first + 2) for first in range(1, len(corners), 3)]
    points = model.create_entity("IfcCartesianPointList3D", corners)
    mesh = model.create_entity("IfcTriangulatedFaceSet", Coordinates=points, CoordIndex=faces)
    return model.create_entity("IfcShapeRepresentation", body, "Body", "Tessellation", [mesh])


class Building:
    """A model that already has a project, site, building and storey."""

    def __init__(self, name: str = "Test building") -> None:
        self.model = ifcopenshell.file(schema="IFC4")
        levels = [
            self._entity(kind, label)
            for kind, label in (
                ("IfcProject", name),
                ("IfcSite", "Plot"),
                ("IfcBuilding", "Main building"),
                ("IfcBuildingStorey", "L1"),
            )
        ]
        api("unit.assign_unit", self.model)  # the default length unit is the millimetre
        for parent, child in zip(levels, levels[1:]):
            api("aggregate.assign_object", self.model, products=[child], relating_object=parent)
        self.storey = levels[-1]
        whole = api("context.add_context", self.model, context_type="Model")
        self.body = api(
            "context.add_context",
            self.model,
            parent=whole,
            context_type="Model",
            context_identifier="Body",
            target_view="MODEL_VIEW",
        )

    def _entity(self, kind: str, label: str, **attributes):
        entity = api("root.create_entity", self.model, ifc_class=kind, name=label)
        for attribute, value in attributes.items():
            setattr(entity, attribute, value)
        return entity

    def room(self, label: str, **attributes):
        """Add a space to the storey."""
        space = self._entity("IfcSpace", label, **attributes)
        api("aggregate.assign_object", self.model, products=[space], relating_object=self.storey)
        return space

    def element(self, kind: str, label: str, **attributes):
        """Add a building element to the storey, without a shape."""
        entity = self._entity(kind, label, **attributes)
        api("spatial.assign_container", self.model, products=[entity], relating_structure=self.storey)
        return entity

    def describe(self, entity, pset_name: str, properties: Mapping[str, object]) -> None:
        """Give an entity a property set."""
        pset = api("pset.add_pset", self.model, product=entity, name=pset_name)
        api("pset.edit_pset", self.model, pset=pset, properties=dict(properties))

    def surface(self, triangles: Iterable[Iterable[Point]]):
        """A body shape made of triangles, given in millimetres."""
        return triangle_shape(self.model, self.body, triangles)

    def block(self, corner: Point, size: Point):
        """A body shape that is a box: its lowest corner and its size, in millimetres."""
        length, depth, height = map(float, size)
        create = self.model.create_entity
        middle = (corner[0] + length / 2, corner[1] + depth / 2)
        profile = create(
            "IfcRectangleProfileDef",
            ProfileType="AREA",
            Position=create("IfcAxis2Placement2D", Location=create("IfcCartesianPoint", middle)),
            XDim=length,
            YDim=depth,
        )
        solid = create(
            "IfcExtrudedAreaSolid",
            SweptArea=profile,
            Position=create("IfcAxis2Placement3D", Location=create("IfcCartesianPoint", (0.0, 0.0, float(corner[2])))),
            ExtrudedDirection=create("IfcDirection", (0.0, 0.0, 1.0)),
            Depth=height,
        )
        return create("IfcShapeRepresentation", self.body, "Body", "SweptSolid", [solid])

    def place(self, entity, shape=None, *, up: float = 0.0) -> None:
        """Put an entity at the origin, raised by ``up`` millimetres, with an optional shape."""
        if shape is not None:
            api("geometry.assign_representation", self.model, product=entity, representation=shape)
        position = np.eye(4)
        position[2, 3] = up
        api("geometry.edit_object_placement", self.model, product=entity, matrix=position, is_si=False)
