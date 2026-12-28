"""Write BCF 2.1 archives (spec 09).

Nothing here imports the rest of the app, so the module can move to another
package unchanged. The caller describes each topic with a :class:`Topic` and
gets the archive back as bytes from :func:`generate_bcf`.
"""

from __future__ import annotations

import io
import math
import re
import struct
import zipfile
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import NAMESPACE_DNS, uuid5

from lxml import etree

VERSION_FILE = "bcf.version"
PROJECT_FILE = "project.bcfp"
EXTENSIONS_FILE = "extensions.xsd"
MARKUP_FILE = "markup.bcf"
# BCF 2.1 asks for these two names even when a topic has more viewpoints.
VIEWPOINT_FILE = "viewpoint.bcfv"
SNAPSHOT_FILE = "snapshot.png"
SNIPPET_FILE = "finding.json"

#: Element colours by priority. The 3D viewer orders them by severity (bcf-colors.js).
PRIORITY_COLOURS = {
    "critical": "C00000",
    "major": "C05000",
    "normal": "FF8C00",
    "minor": "107C10",
}
UNRATED_COLOUR = "7F7F7F"
RELATED_COLOUR = "0070C0"

_XS = "http://www.w3.org/2001/XMLSchema"
_NAMESPACE = uuid5(NAMESPACE_DNS, "bim-guard.xyz")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_IFC_GUID = re.compile(r"[0-3][0-9A-Za-z_$]{21}")
_NOT_XML = re.compile("[^\t\n\r -퟿-�\U00010000-\U0010ffff]")
_FIELD_OF_VIEW = 60.0  # degrees; BCF 2.1 allows 45 to 60

Point = tuple[float, float, float]


@dataclass(frozen=True)
class Camera:
    """Where a view is taken from and what it looks at, in millimetres."""

    position_mm: Point
    target_mm: Point

    @classmethod
    def facing(cls, point_mm: Sequence[float] | None) -> Camera | None:
        """Return a view of a point from a few metres away, or None without a real point."""
        try:
            x, y, z = (float(value) for value in point_mm or ())
        except (TypeError, ValueError):
            return None
        return cls(position_mm=(x - 4000, y - 4000, z + 3000), target_mm=(x, y, z))


@dataclass(frozen=True)
class DocumentReference:
    """A document that a topic cites, with a link only if one is known."""

    description: str
    url: str = ""


@dataclass(frozen=True)
class Topic:
    """The content of one BCF topic. Fields left empty are not written."""

    id: str
    title: str
    description: str = ""
    priority: str = ""
    status: str = ""
    type: str = ""
    assigned_to: str = ""
    due_date: date | None = None
    labels: Sequence[str] = ()
    author: str = "BIM-Guard"
    element: str = ""
    related_elements: Sequence[str] = ()
    camera: Camera | None = None
    source_files: Sequence[str] = ()
    document_references: Sequence[DocumentReference] = ()
    #: Ids of other topics. Those that are not in the same archive are left out.
    related_topics: Sequence[str] = ()
    #: JSON text to attach as a file.
    snippet: str = ""
    # ISO 19650 fields. BCF 2.1 has no place for them, so they become labels.
    project_code: str = ""
    originator: str = ""
    suitability: str = ""
    revision: str = ""
    cde_state: str = ""


def topic_guid(finding_id: str) -> str:
    """Return the topic GUID for a finding id: always the same one, and always a UUID."""
    if _UUID.fullmatch(finding_id):
        return finding_id.lower()
    return str(uuid5(_NAMESPACE, finding_id))


def is_ifc_guid(value: object) -> bool:
    """Tell whether a value is a valid IFC GlobalId."""
    return isinstance(value, str) and _IFC_GUID.fullmatch(value) is not None


def generate_bcf(
    topics: Iterable[Topic],
    *,
    project_id: str = "",
    project_name: str = "",
    created: datetime | None = None,
) -> bytes:
    """Return a BCF 2.1 archive holding the topics, in the order given.

    Raises:
        ValueError: if two topics share an id.
    """
    topics = list(topics)
    created = (created or datetime.now(UTC)).astimezone(UTC)
    guids = {topic_guid(topic.id) for topic in topics}
    if len(guids) != len(topics):
        raise ValueError("Every BCF topic needs an id of its own.")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:

        def add(name: str, content: bytes) -> None:
            entry = zipfile.ZipInfo(name, created.timetuple()[:6])
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, content)

        add(VERSION_FILE, _version_xml())
        add(PROJECT_FILE, _project_xml(project_id, project_name))
        add(EXTENSIONS_FILE, _extensions_xml(topics))
        for index, topic in enumerate(topics, start=1):
            folder = topic_guid(topic.id)
            add(f"{folder}/{MARKUP_FILE}", _markup_xml(topic, index, created, guids))
            add(f"{folder}/{VIEWPOINT_FILE}", _viewpoint_xml(topic))
            add(f"{folder}/{SNAPSHOT_FILE}", _PLACEHOLDER_PNG)
            if topic.snippet:
                add(f"{folder}/{SNIPPET_FILE}", topic.snippet.encode(errors="backslashreplace"))
    return buffer.getvalue()


# ── XML helpers ───────────────────────────────────────────────────────────


def _clean(text: object) -> str:
    """Remove characters that XML 1.0 does not allow, and outer white space."""
    return _NOT_XML.sub("", str(text)).strip()


def _add(parent: etree._Element, tag: str, value: object = None, **attributes: str) -> None:
    """Append an element with text, or nothing when there is no text to write."""
    text = "" if value is None else _clean(value)
    if text:
        etree.SubElement(parent, tag, attributes).text = text


def _xml(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(text for text in map(_clean, values) if text))


# ── Files at the root of the archive ──────────────────────────────────────


def _version_xml() -> bytes:
    root = etree.Element("Version", VersionId="2.1")
    _add(root, "DetailedVersion", "2.1")
    return _xml(root)


def _project_xml(project_id: str, project_name: str) -> bytes:
    root = etree.Element("ProjectExtension")
    if project_id:
        project = etree.SubElement(root, "Project", ProjectId=topic_guid(f"project:{project_id}"))
        _add(project, "Name", project_name)
    _add(root, "ExtensionSchema", EXTENSIONS_FILE)
    return _xml(root)


def _extensions_xml(topics: Sequence[Topic]) -> bytes:
    """Narrow the four open lists of markup.xsd to the values this archive uses."""
    used = {
        "TopicType": _unique(topic.type for topic in topics),
        "TopicStatus": _unique(topic.status for topic in topics),
        "TopicLabel": _unique(label for topic in topics for label in _labels(topic)),
        "Priority": _unique(topic.priority for topic in topics),
    }
    root = etree.Element(f"{{{_XS}}}schema", nsmap={"xs": _XS})
    redefine = etree.SubElement(root, f"{{{_XS}}}redefine", schemaLocation="markup.xsd")
    for name, values in used.items():
        if values:
            simple_type = etree.SubElement(redefine, f"{{{_XS}}}simpleType", name=name)
            restriction = etree.SubElement(simple_type, f"{{{_XS}}}restriction", base=name)
            for value in values:
                etree.SubElement(restriction, f"{{{_XS}}}enumeration", value=value)
    return _xml(root)


# ── Files of one topic ────────────────────────────────────────────────────


def _labels(topic: Topic) -> list[str]:
    iso_19650 = {
        "Project": topic.project_code,
        "Originator": topic.originator,
        "Suitability": topic.suitability,
        "Revision": topic.revision,
        "CDE state": topic.cde_state,
    }
    return _unique([*topic.labels, *(f"{name}: {value}" for name, value in iso_19650.items() if value)])


def _markup_xml(topic: Topic, index: int, created: datetime, guids: set[str]) -> bytes:
    """Return the markup. The order of the elements is fixed by markup.xsd."""
    guid = topic_guid(topic.id)
    root = etree.Element("Markup")
    source_files = _unique(topic.source_files)
    if source_files:
        header = etree.SubElement(root, "Header")
        for name in source_files:
            _add(etree.SubElement(header, "File", isExternal="true"), "Filename", name)

    node = etree.SubElement(root, "Topic", Guid=guid)
    for attribute, value in (("TopicType", topic.type), ("TopicStatus", topic.status)):
        if _clean(value):
            node.set(attribute, _clean(value))
    etree.SubElement(node, "Title").text = _clean(topic.title) or _clean(topic.id)
    _add(node, "Priority", topic.priority)
    _add(node, "Index", index)
    for label in _labels(topic):
        _add(node, "Labels", label)
    _add(node, "CreationDate", created.strftime("%Y-%m-%dT%H:%M:%SZ"))
    etree.SubElement(node, "CreationAuthor").text = _clean(topic.author)
    if topic.due_date:
        _add(node, "DueDate", topic.due_date.strftime("%Y-%m-%dT00:00:00Z"))
    _add(node, "AssignedTo", topic.assigned_to)
    _add(node, "Description", topic.description)
    if topic.snippet:
        snippet = etree.SubElement(node, "BimSnippet", SnippetType="JSON", isExternal="false")
        _add(snippet, "Reference", SNIPPET_FILE)
        etree.SubElement(snippet, "ReferenceSchema")  # required, but there is no schema to name
    for reference in topic.document_references:
        document = etree.SubElement(node, "DocumentReference")
        if reference.url:
            document.set("isExternal", "true")
            _add(document, "ReferencedDocument", reference.url)
        _add(document, "Description", reference.description)
    for related in dict.fromkeys(map(topic_guid, topic.related_topics)):
        if related in guids and related != guid:
            etree.SubElement(node, "RelatedTopic", Guid=related)

    viewpoint = etree.SubElement(root, "Viewpoints", Guid=_viewpoint_guid(topic))
    _add(viewpoint, "Viewpoint", VIEWPOINT_FILE)
    _add(viewpoint, "Snapshot", SNAPSHOT_FILE)
    return _xml(root)


def _viewpoint_guid(topic: Topic) -> str:
    return topic_guid(f"{topic.id}/viewpoint")


def _viewpoint_xml(topic: Topic) -> bytes:
    """Return the viewpoint. The order of the elements is fixed by visinfo.xsd."""
    main = [topic.element] if is_ifc_guid(topic.element) else []
    related = [guid for guid in dict.fromkeys(topic.related_elements) if is_ifc_guid(guid) and guid not in main]
    colour = PRIORITY_COLOURS.get(_clean(topic.priority).lower(), UNRATED_COLOUR)

    root = etree.Element("VisualizationInfo", Guid=_viewpoint_guid(topic))
    components = etree.SubElement(root, "Components")
    if main or related:
        _add_components(etree.SubElement(components, "Selection"), [*main, *related])
    etree.SubElement(components, "Visibility", DefaultVisibility="true")
    if main or related:
        coloring = etree.SubElement(components, "Coloring")
        for value, elements in ((colour, main), (RELATED_COLOUR, related)):
            if elements:
                _add_components(etree.SubElement(coloring, "Color", Color=value), elements)
    if topic.camera:
        _add_camera(root, topic.camera)
    return _xml(root)


def _add_components(parent: etree._Element, guids: Iterable[str]) -> None:
    for guid in guids:
        etree.SubElement(parent, "Component", IfcGuid=guid)


def _add_camera(root: etree._Element, camera: Camera) -> None:
    """Append a camera in metres, unless its coordinates do not describe a view."""
    position = [value / 1000 for value in camera.position_mm]
    toward = [target / 1000 - own for target, own in zip(camera.target_mm, position, strict=True)]
    distance = math.hypot(*toward)
    if not math.isfinite(sum(position)) or not math.isfinite(distance) or distance == 0:
        return
    direction = [value / distance for value in toward]
    looks_straight_up_or_down = abs(direction[2]) > 0.999
    up = (0.0, 1.0, 0.0) if looks_straight_up_or_down else (0.0, 0.0, 1.0)

    node = etree.SubElement(root, "PerspectiveCamera")
    for tag, vector in (("CameraViewPoint", position), ("CameraDirection", direction), ("CameraUpVector", up)):
        parent = etree.SubElement(node, tag)
        for axis, value in zip("XYZ", vector, strict=True):
            _add(parent, axis, round(value, 6))
    _add(node, "FieldOfView", _FIELD_OF_VIEW)


# ── Snapshot ──────────────────────────────────────────────────────────────


def _plain_png(width: int, height: int, grey: int) -> bytes:
    """Return a PNG of one shade of grey."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)  # 8-bit greyscale
    rows = (b"\0" + bytes([grey]) * width) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


#: No image of the model is available when an archive is written.
_PLACEHOLDER_PNG = _plain_png(320, 180, grey=224)
