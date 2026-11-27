"""Floor-plan geometry and a headless check of the styled Blender scene."""

import json
import runpy
import shutil
import subprocess
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1] / "skills" / "tool-blender-floor-plan"
MODULE = runpy.run_path(str(SKILL / "scripts" / "build_scene.py"))
parse_plan = MODULE["parse_plan"]


@pytest.fixture
def plan():
    return json.loads((SKILL / "assets" / "two-rooms.json").read_text(encoding="utf-8"))


def test_measured_apertures_produce_the_correct_wall_sections(plan):
    _, walls, _, _ = parse_plan(plan)
    boxes = {box.name: box for box in walls}
    sill, lintel = boxes["South sill 1"], boxes["Partition lintel 1"]
    assert sill.center == pytest.approx((2, 0, 0.45))
    assert sill.size == pytest.approx((1.6, 0.18, 0.9))
    assert lintel.center == pytest.approx((4, 2.1, 2.4))
    assert lintel.size == pytest.approx((1, 0.14, 0.5))
    assert "Partition sill 1" not in boxes


def test_walkthrough_checks_the_doorway_between_waypoints(plan):
    rooms, _, _, route = parse_plan(plan)
    assert len(rooms) == 2
    assert [frame for frame, _, _ in route] == [49, 83, 114, 135]
    # Both endpoints remain in the rooms. The step between them now hits the partition.
    for waypoint in plan["walkthrough"]:
        waypoint["position"][1] = 0.8
    with pytest.raises(ValueError, match="segment 2 crosses Partition span 1"):
        parse_plan(plan)


def test_overlapping_openings_are_rejected(plan):
    plan["walls"][0]["openings"].append([2.8, 1.0, 0.9, 2.3])
    with pytest.raises(ValueError, match="South: opening 2 overlaps"):
        parse_plan(plan)


def test_decimal_openings_can_touch_each_other_and_the_wall_end():
    wall = {"name": "Short wall", "start": [0, 0], "end": [0.4, 0], "thickness": 0.1,
            "openings": [[0.1, 0.2, 0, 2], [0.3, 0.1, 0, 2]]}
    boxes = list(MODULE["wall_boxes"](wall, 2.5))
    assert [box.name for box in boxes] == ["Short wall span 1", "Short wall lintel 1", "Short wall lintel 2"]
    assert [box.size[0] for box in boxes] == pytest.approx([0.1, 0.2, 0.1])


def test_self_crossing_room_polygon_is_rejected(plan):
    plan["rooms"][0]["outline"] = [[0, 0], [4, 0], [0, 3], [4, 4], [0, 4]]
    with pytest.raises(ValueError, match="Living room: floor polygon crosses itself"):
        parse_plan(plan)


def test_rotated_furniture_is_part_of_the_scene_and_camera_clearance(plan):
    _, _, furniture, _ = parse_plan(plan)
    chair = next(box for box in furniture if box.name == "Chair")
    assert chair.center == pytest.approx((5.7, 2.8, 0.47))
    assert chair.size == pytest.approx((0.48, 0.48, 0.94))
    assert chair.angle == pytest.approx(0.20943951)

    plan["furniture"].append({"name": "Bookcase", "center": [4.9, 2.1], "size": [0.6, 1, 2], "angle": 35})
    with pytest.raises(ValueError, match="segment 2 crosses Bookcase"):
        parse_plan(plan)


def test_seaside_plaza_has_a_four_second_walk_and_checks_the_paving():
    plaza = json.loads((SKILL / "assets" / "seaside-plaza.json").read_text(encoding="utf-8"))
    rooms, walls, _, route = parse_plan(plaza)
    assert len(rooms) == 1 and not walls
    assert route[0][0] == 49 and route[-1][0] == 145
    original_z = plaza["walkthrough"][0]["position"][2]
    plaza["walkthrough"][0]["position"][2] = .005
    with pytest.raises(ValueError, match="walkthrough waypoints must stay on the paved side"):
        parse_plan(plaza)
    plaza["walkthrough"][0]["position"][2] = original_z
    # Both waypoints clear the paving locally. A landward bend between them crosses the shot.
    plaza["plaza"]["paving_edge"][1][1] = 6.8
    plaza["walkthrough"] = [plaza["walkthrough"][i] for i in (0, -1)]
    with pytest.raises(ValueError, match="segment 1 leaves the plaza paving"):
        parse_plan(plaza)


@pytest.mark.parametrize("width", [4.19, 4.66, 25.110000000000003])
@pytest.mark.skipif(shutil.which("blender") is None, reason="requires headless Blender")
def test_edited_small_plaza_keeps_detail_inside_its_extent(tmp_path, width):
    depth = 8 if width == 4.66 else 6
    paving = [[0, 2], [.93, 2], [.95, 5], [width, 5]] if width == 4.66 else [[0, 3.8], [width, 3.8]]
    plan = {
        "wall_height": .1,
        "rooms": [{"name": "Test plaza", "outline": [[0, 0], [width, 0], [width, depth], [0, depth]]}],
        "walls": [],
        "plaza": {
            "shore": [[x, 1.4 if width == 4.66 else 3.3] for x, _ in paving], "paving_edge": paving,
            "walk_width": 1, "tree_pits": [], "benches": [],
            "gardens": [{"center": [.15, depth - .15], "size": [.3, .3]}],
        },
    }
    source, out = tmp_path / "plan.json", tmp_path / "render"
    source.write_text(json.dumps(plan), encoding="utf-8")
    blender = [shutil.which("blender"), "--background", "--factory-startup", "--python-exit-code", "1"]
    built = subprocess.run([*blender, "-t", "4", "--python", str(SKILL / "scripts/build_scene.py"),
                            "--", str(source), "--out", str(out), "--style", "manly-coastal",
                            "--size", "128", "96", "--samples", "1"], capture_output=True, text=True, timeout=90)
    assert built.returncode == 0, built.stdout + built.stderr
    probe = f"""
import bpy
scene = bpy.context.scene
bpy.context.view_layer.update()
paving = {paving!r}
for obj in scene.collection.children['Seafront plaza'].objects:
    if obj.type == 'MESH':
        for vertex in obj.data.vertices:
            x, y, _ = obj.matrix_world @ vertex.co
            assert -1e-6 <= x <= {width!r} + 1e-6 and -1e-6 <= y <= {depth!r} + 1e-6, (obj.name, x, y)
            if obj.name.startswith('Promenade expansion joint'):
                x = min(x, {width!r})
                a, b = next((a, b) for a, b in zip(paving, paving[1:]) if x <= b[0])
                base = a[1] + (b[1]-a[1]) * (x-a[0]) / (b[0]-a[0])
                assert base - 1e-5 <= y <= base + 1 + 1e-5, (obj.name, x, y, base)
for label, axis, outward in (('lip 1', 'y', -1), ('lip 2', 'y', 1), ('west edge', 'x', -1), ('east edge', 'x', 1)):
    assert all(getattr(face.normal, axis) * outward > 0 for face in bpy.data.objects[f'Sea / {{label}}'].data.polygons), label
"""
    checked = subprocess.run([*blender, str(out / "floor-plan.blend"), "--python-expr", probe],
                             capture_output=True, text=True, timeout=35)
    assert checked.returncode == 0, checked.stdout + checked.stderr


@pytest.mark.parametrize(("style", "size"), [("blockout", (640, 360)), ("manly-coastal", (640, 360)),
                                            ("colored-linework", (1280, 720))])
def test_cli_uses_the_selected_styles_default_size(style, size, plan, tmp_path, monkeypatch):
    source = tmp_path / "plan.json"
    source.write_text(json.dumps(plan), encoding="utf-8")
    calls = []

    def capture(parsed, out, render_size, samples, film, **options):
        calls.append((options["style"], render_size))

    main = MODULE["main"]
    monkeypatch.setitem(main.__globals__, "build_scene", capture)
    main([str(source), "--out", str(tmp_path / "render"), "--style", style])
    assert calls == [(style, size)]


@pytest.mark.skipif(shutil.which("blender") is None, reason="requires headless Blender")
def test_manly_coastal_applies_materials_and_preserves_window_crossing(plan, tmp_path):
    plan["walkthrough"] = [
        {"time": 0, "position": [2, -1, 1.6], "look_at": [2, 2, 1.6]},
        {"time": 0.25, "position": [2, 1, 1.6], "look_at": [2, 2, 1.6]},
    ]
    source, out = tmp_path / "plan.json", tmp_path / "render"
    source.write_text(json.dumps(plan), encoding="utf-8")
    blender = [shutil.which("blender"), "--background", "--factory-startup", "--python-exit-code", "1"]
    built = subprocess.run([*blender, "--python", str(SKILL / "scripts" / "build_scene.py"), "--",
                            str(source), "--out", str(out), "--style", "manly-coastal", "--size", "256", "160",
                            "--samples", "1"], capture_output=True, text=True, timeout=90)
    assert built.returncode == 0, built.stdout + built.stderr
    assert "Manly Coastal" in (out / "review.html").read_text(encoding="utf-8")
    check = """
import bpy
scene = bpy.context.scene
assert scene['Floor Plan Style'] == 'Manly Coastal'
assert bpy.data.objects['Living room'].data.materials[0].name == 'Manly Coastal / White oak boards'
assert bpy.data.objects['South opening 1 / Window ledge']
assert bpy.data.objects.get('South opening 1 / Window mullion') is None
assert bpy.data.objects['East opening 1 / Window mullion']
seat = bpy.data.objects['Sofa / Seat cushion']
scene.frame_set(1)
assert seat.hide_render
scene.frame_set(49)
assert not seat.hide_render
"""
    checked = subprocess.run([*blender, str(out / "floor-plan.blend"), "--python-expr", check],
                             capture_output=True, text=True, timeout=30)
    assert checked.returncode == 0, checked.stdout + checked.stderr


@pytest.mark.skipif(shutil.which("blender") is None, reason="requires headless Blender")
def test_colored_linework_renders_the_plan_review_and_film(plan, tmp_path):
    # Cross the measured window to exercise the same fitting clearance as Manly Coastal.
    plan["walkthrough"] = [
        {"time": 0, "position": [2, -1, 1.6], "look_at": [2, 2, 1.6]},
        {"time": 0.25, "position": [2, 1, 1.6], "look_at": [2, 2, 1.6]},
    ]
    source, out = tmp_path / "plan.json", tmp_path / "linework"
    source.write_text(json.dumps(plan), encoding="utf-8")
    blender = [shutil.which("blender"), "--background", "--factory-startup", "--python-exit-code", "1"]
    built = subprocess.run([*blender, "-t", "4", "--python", str(SKILL / "scripts" / "build_scene.py"),
                            "--", str(source), "--out", str(out), "--style", "colored-linework",
                            "--size", "96", "64", "--samples", "1", "--film"],
                           capture_output=True, text=True, timeout=180)
    assert built.returncode == 0, built.stdout + built.stderr
    shots = json.loads((out / "shots.json").read_text(encoding="utf-8"))
    assert shots["style"] == "colored-linework" and shots["interior_start"] == 48
    assert next(out.glob("walkthrough-*.mp4")).stat().st_size > 0
    review = (out / "review.html").read_text(encoding="utf-8")
    assert "<h1>Colored Linework</h1>" in review and "First interior view" in review

    reference = tmp_path / "coastal"
    built = subprocess.run([*blender, "-t", "4", "--python", str(SKILL / "scripts" / "build_scene.py"),
                            "--", str(source), "--out", str(reference), "--style", "manly-coastal",
                            "--size", "96", "64", "--samples", "1"], capture_output=True, text=True, timeout=90)
    assert built.returncode == 0, built.stdout + built.stderr

    check = """
import hashlib
import json
import bpy
scene = bpy.context.scene
underlays = [obj for obj in scene.objects if obj.get('floor_plan_render_underlay')]
if scene['Floor Plan Style'] == 'Colored Linework':
    sheet, = underlays
    assert sheet.location.z < 0
    assert scene.render.use_freestyle and scene.camera.name == 'Overview'
    assert scene.frame_current == 48
    window = bpy.data.objects['South opening 1 / Window ledge']
    marks = [obj.data.materials[0].line_color[:] for obj in (
        window, bpy.data.objects['Sofa / Seat cushion'], bpy.data.objects['North end span'])]
    assert len(set(marks)) == 3
    outlines = bpy.context.view_layer.freestyle_settings.linesets.active
    assert outlines.select_by_collection and outlines.collection_negation == 'EXCLUSIVE'
    assert set(outlines.collection.objects) == {sheet}
    ink = outlines.linestyle
    assert .6 < ink.alpha < .7 and 1 <= ink.thickness < 2
    assert ink.color_modifiers['Ink by material'].material_attribute == 'LINE'
    assert scene.cycles.max_bounces == 0 and not scene.cycles.use_animated_seed
    for tree in (scene.world.node_tree, window.data.materials[0].node_tree):
        tex = next(node for node in tree.nodes if node.type == 'TEX_COORD')
        assert tex.outputs['Window'].is_linked
    surface = next(node for node in window.data.materials[0].node_tree.nodes if node.type == 'OUTPUT_MATERIAL')
    assert surface.inputs['Surface'].links[0].from_node.type == 'EMISSION'
    distance, = [node for node in window.data.materials[0].node_tree.nodes if node.bl_idname == 'ShaderNodeCameraData']
    contrast = distance.outputs['View Distance'].links[0].to_node
    assert contrast.outputs['Result'].is_linked
    assert contrast.inputs['To Min'].default_value < .3
    assert contrast.inputs['To Max'].default_value == 1
    floor = bpy.data.objects['Living room']
    distances = []
    for obj in (window, floor, sheet):
        tree = obj.data.materials[0].node_tree
        contact, = [node for node in tree.nodes if node.type == 'AMBIENT_OCCLUSION']
        assert contact.outputs['AO'].is_linked
        distances.append(contact.inputs['Distance'].default_value)
    assert 0 < distances[0] < distances[1] < distances[2] < .5
else:
    assert not underlays

def snapshot(frame):
    scene.frame_set(frame)
    camera = scene.camera
    meshes = []
    for obj in sorted(scene.objects, key=lambda item: item.name):
        if obj.type != 'MESH' or obj in underlays:
            continue
        coords = [tuple(obj.matrix_world @ vertex.co) for vertex in obj.data.vertices]
        faces = [tuple(face.vertices) for face in obj.data.polygons]
        meshes.append((obj.name, coords, faces, obj.hide_render))
    return (camera.name, tuple(camera.location), tuple(camera.rotation_euler), camera.data.lens,
            camera.data.ortho_scale, meshes)

data = json.dumps([snapshot(frame) for frame in (1, 24, 48, 49, 52, scene.frame_end)])
print('SCENE MATCH ' + hashlib.sha256(data.encode()).hexdigest())
"""
    geometry = []
    for rendered in (out, reference):
        checked = subprocess.run([*blender, str(rendered / "floor-plan.blend"), "--python-expr", check],
                                 capture_output=True, text=True, timeout=30)
        assert checked.returncode == 0, checked.stdout + checked.stderr
        geometry.append(next(line for line in checked.stdout.splitlines() if line.startswith("SCENE MATCH ")))
    assert geometry[0] == geometry[1]
