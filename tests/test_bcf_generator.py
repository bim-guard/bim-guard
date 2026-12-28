"""The BCF 2.1 writer meets the requirements B1 to B12 of spec 09."""

import io
import json
import time
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from lxml import etree
from PIL import Image

from app.modules.reporter.bcf_generator import (
    RELATED_COLOUR,
    Camera,
    DocumentReference,
    Topic,
    generate_bcf,
    is_ifc_guid,
    topic_guid,
)
from app.services.bcf_importer import parse_bcfzip
from tests.bcf_checks import markups, open_valid_archive, viewpoints

pytestmark = pytest.mark.export

DOOR = "2O2Fr$t4X7Zf8NOew3FL01"
WALL = "1hOSvn6df7F8_7GcBWlS8Z"
NOW = datetime(2026, 5, 4, 3, 2, 1, tzinfo=UTC)
XS = "{http://www.w3.org/2001/XMLSchema}"

FULL = Topic(
    id="RULE-0001",
    title='Door <B&W> is "too narrow"',
    description="Line one\nLine two",
    priority="Major",
    status="Open",
    type="Issue",
    assigned_to="Architect",
    due_date=date(2026, 6, 7),
    labels=("CODE", "High"),
    author="reviewer@example.com",
    element=DOOR,
    related_elements=(WALL,),
    camera=Camera.facing((1000, 2000, 3000)),
    source_files=("house.ifc",),
    document_references=(DocumentReference("Code 9.8"), DocumentReference("Link", url="https://example.com/a")),
    related_topics=("RULE-0002", "not in this archive"),
    snippet=json.dumps({"id": "RULE-0001"}),
    project_code="PRJ",
    originator="ABC",
    suitability="S2",
    revision="P01",
    cde_state="SHARED",
)
BARE = Topic(id="RULE-0002", title="Only a title")
MIXED = [FULL, BARE, Topic(id="RULE-0003", title="مخرج الطوارئ", type="Data quality", element="unknown")]


def write(*topics: Topic) -> dict[str, bytes]:
    return open_valid_archive(generate_bcf(topics, project_id="14", project_name="House", created=NOW))


def test_b01_archive_has_the_root_files_and_a_folder_per_topic():
    files = write(*MIXED)
    folders = {name.split("/")[0] for name in files if "/" in name}

    assert {"bcf.version", "project.bcfp", "extensions.xsd"} <= files.keys()
    assert etree.fromstring(files["project.bcfp"]).findtext("ExtensionSchema") == "extensions.xsd"
    assert folders == {topic_guid(topic.id) for topic in MIXED}
    for folder in folders:
        assert {f"{folder}/{name}" for name in ("markup.bcf", "viewpoint.bcfv", "snapshot.png")} <= files.keys()
    for markup in markups(files):  # the names in the markup are the names in the archive
        folder = markup.find("Topic").get("Guid")
        assert f"{folder}/{markup.findtext('Viewpoints/Viewpoint')}" in files
        assert f"{folder}/{markup.findtext('Viewpoints/Snapshot')}" in files
        snippet = markup.findtext("Topic/BimSnippet/Reference")
        assert snippet is None or f"{folder}/{snippet}" in files


def test_b02_every_file_validates_with_all_fields_set_and_with_none():
    write(FULL, BARE)  # validates


def test_b03_guids_are_stable_uuids():
    assert topic_guid("RULE-0001") == topic_guid("RULE-0001")
    assert topic_guid("RULE-0001") != topic_guid("RULE-0002")
    assert str(uuid.UUID(topic_guid("RULE-0001"))) == topic_guid("RULE-0001")
    assert generate_bcf(MIXED, created=NOW) == generate_bcf(MIXED, created=NOW)

    own = "0A1B2C3D-0000-4000-8000-000000000001"
    assert topic_guid(own) == own.lower()


def test_b03_two_topics_cannot_share_an_id():
    with pytest.raises(ValueError, match="id of its own"):
        generate_bcf([BARE, BARE])


@pytest.mark.parametrize(
    "value", ["", "unknown", None, DOOR[:-1], DOOR + "0", "4" + DOOR[1:], "2O2Fr,t4X7Zf8NOew3FL01", DOOR + "\n"]
)
def test_b04_invalid_ifc_guids_are_left_out(value):
    assert not is_ifc_guid(value)
    files = write(replace(BARE, element=value, related_elements=(value,)))
    assert b"IfcGuid" not in b"".join(data for name, data in files.items() if name.endswith(".bcfv"))


def test_b05_viewpoint_selects_and_colours_the_elements():
    colours = set()
    for priority in ("Critical", "Major", "Normal", "Minor", ""):
        (view,) = viewpoints(write(replace(FULL, priority=priority, related_elements=(WALL, DOOR, WALL))))
        assert [c.get("IfcGuid") for c in view.findall("Components/Selection/Component")] == [DOOR, WALL]
        main, related = view.findall("Components/Coloring/Color")
        assert [main.find("Component").get("IfcGuid"), related.find("Component").get("IfcGuid")] == [DOOR, WALL]
        assert related.get("Color") == RELATED_COLOUR
        colours.add(main.get("Color"))
    assert len(colours) == 5 and RELATED_COLOUR not in colours


def test_b06_camera_is_in_metres_and_looks_at_the_point():
    (view,) = viewpoints(write(FULL))
    camera = view.find("PerspectiveCamera")
    position, direction = (
        [float(camera.findtext(f"{tag}/{axis}")) for axis in "XYZ"] for tag in ("CameraViewPoint", "CameraDirection")
    )

    assert position == pytest.approx([-3.0, -2.0, 6.0])
    distance = sum((own - target) ** 2 for own, target in zip(position, (1, 2, 3))) ** 0.5
    seen = [own + distance * step for own, step in zip(position, direction)]
    assert seen == pytest.approx([1, 2, 3], abs=1e-4)


@pytest.mark.parametrize("point", [None, (), (1, 2), (1, 2, None), ("a", "b", "c")])
def test_b06_no_camera_without_coordinates(point):
    assert Camera.facing(point) is None


@pytest.mark.parametrize(
    "camera",
    [
        None,
        Camera.facing((float("nan"), 0, 0)),
        Camera.facing((float("inf"), 0, 0)),
        Camera((1, 2, 3), (1, 2, 3)),
    ],
)
def test_b06_no_camera_without_a_real_view(camera):
    (view,) = viewpoints(write(replace(FULL, camera=camera)))
    assert view.find("PerspectiveCamera") is None


def test_b06_the_origin_is_a_real_point():
    (view,) = viewpoints(write(replace(FULL, camera=Camera.facing((0, 0, 0)))))
    assert view.find("PerspectiveCamera") is not None


def test_b07_text_is_escaped_and_forbidden_characters_are_removed():
    title = 'A<b> & "c" \'d\' \x00\x0b\x1f\ufffe\ud800 باب ضيق 🚪'
    files = write(replace(FULL, title=title, description=title, type=title, labels=(title,), assigned_to=title))
    topic = markups(files)[0].find("Topic")

    expected = 'A<b> & "c" \'d\'  باب ضيق 🚪'
    for text in (topic.findtext("Title"), topic.findtext("Description"), topic.get("TopicType")):
        assert text == expected


def test_b08_extensions_list_exactly_the_values_used():
    extensions = etree.fromstring(write(*MIXED)["extensions.xsd"])
    listed = {
        node.get("name"): {value.get("value") for value in node.iter(f"{XS}enumeration")}
        for node in extensions.iter(f"{XS}simpleType")
    }
    assert listed == {
        "TopicType": {"Issue", "Data quality"},
        "TopicStatus": {"Open"},
        "Priority": {"Major"},
        "TopicLabel": {
            "CODE",
            "High",
            "Project: PRJ",
            "Originator: ABC",
            "Suitability: S2",
            "Revision: P01",
            "CDE state: SHARED",
        },
    }


def test_b09_empty_fields_are_omitted():
    (markup,) = markups(write(replace(BARE, description="  ", labels=("", " "))))
    assert [node.tag for node in markup] == ["Topic", "Viewpoints"]
    assert [node.tag for node in markup.find("Topic")] == ["Title", "Index", "CreationDate", "CreationAuthor"]
    assert set(markup.find("Topic").keys()) == {"Guid"}


def test_b10_snapshot_is_a_valid_png():
    (snapshot,) = [data for name, data in write(BARE).items() if name.endswith(".png")]
    with Image.open(io.BytesIO(snapshot)) as image:
        image.load()
        assert image.format == "PNG"


def test_b11_no_topics_gives_a_valid_archive():
    assert write().keys() == {"bcf.version", "project.bcfp", "extensions.xsd"}


def test_b12_five_thousand_topics_take_under_ten_seconds():
    topics = [replace(FULL, id=f"RULE-{number}") for number in range(5000)]
    started = time.perf_counter()
    content = generate_bcf(topics)
    assert time.perf_counter() - started < 10
    assert len(parse_bcfzip(content)) == 5000


def test_related_topics_point_only_into_the_archive():
    full, _ = markups(write(FULL, BARE))
    assert [node.get("Guid") for node in full.findall("Topic/RelatedTopic")] == [topic_guid("RULE-0002")]


def test_the_importer_reads_the_same_content_back():
    topics = {topic["guid"]: topic for topic in parse_bcfzip(generate_bcf(MIXED, created=NOW))}
    full = topics[topic_guid(FULL.id).upper()]
    (viewpoint,) = full["viewpoints"]

    expected = {
        "title": FULL.title,
        "description": FULL.description,
        "priority": "Major",
        "topic_type": "Issue",
        "topic_status": "Open",
        "assigned_to": "Architect",
        "due_date": "2026-06-07",
        "creation_author": "reviewer@example.com",
        "creation_date": "2026-05-04T03:02:01Z",
    }
    assert {key: full[key] for key in expected} == expected
    assert full["component_guids"] == [DOOR, WALL]
    assert full["labels"][:2] == ["CODE", "High"]
    assert [part["ifc_guid"] for part in viewpoint["components"]["selection"]] == [DOOR, WALL]
    assert viewpoint["perspective_camera"]["camera_view_point"] == {"x": -3.0, "y": -2.0, "z": 6.0}
    assert {topic["title"] for topic in topics.values()} == {topic.title for topic in MIXED}
