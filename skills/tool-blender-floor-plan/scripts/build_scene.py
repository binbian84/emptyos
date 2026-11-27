"""Build an editable Blender scene from a measured floor plan in JSON."""

from __future__ import annotations

import argparse
import base64
import json
import math
import runpy
import sys
import tempfile
from dataclasses import dataclass
from itertools import pairwise, product
from pathlib import Path
from types import SimpleNamespace

FPS = 24
WALK_START = 2 * FPS + 1
PLAN_TOLERANCE = 1e-8  # absorb floating-point roundoff at shared endpoints
STYLES_FILE = Path(__file__).resolve().parents[1] / "styles.json"
COLORS = {
    "Floors": (0.44, 0.29, 0.17, 1),
    "Walls": (0.78, 0.77, 0.69, 1),
    "Furniture": (0.12, 0.32, 0.31, 1),
}


@dataclass(frozen=True)
class Box:
    name: str
    center: tuple[float, float, float]
    size: tuple[float, float, float]
    angle: float = 0.0
    opening_trim: bool = False

    def bounds_xy(self):
        width, depth, _ = self.size
        cosine, sine = abs(math.cos(self.angle)), abs(math.sin(self.angle))
        dx, dy = (width * cosine + depth * sine) / 2, (width * sine + depth * cosine) / 2
        x, y, _ = self.center
        return (x - dx, y - dy), (x + dx, y + dy)

    def blocks(self, start, end):
        """Clip the camera segment against the box in its own coordinates."""
        cosine, sine = math.cos(self.angle), math.sin(self.angle)

        def local(point):
            x, y, z = (value - origin for value, origin in zip(point, self.center, strict=True))
            return x * cosine + y * sine, -x * sine + y * cosine, z

        entry, exit_ = 0.0, 1.0
        for a, b, size in zip(local(start), local(end), self.size, strict=True):
            half = size / 2 + 0.08  # keep the 5 cm camera near plane clear
            if abs(b - a) < 1e-9:
                if abs(a) > half:
                    return False
                continue
            near, far = sorted(((-half - a) / (b - a), (half - a) / (b - a)))
            entry, exit_ = max(entry, near), min(exit_, far)
            if entry > exit_:
                return False
        return True


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"expected a finite number, got {value!r}")
    return float(value)


def coordinates(value, count):
    if not isinstance(value, list) or len(value) != count:
        raise ValueError(f"expected {count} coordinates, got {value!r}")
    return tuple(map(number, value))


def segments_intersect(a, b, c, d):
    def side(start, end, point):
        start_x, start_y = start
        end_x, end_y = end
        x, y = point
        cross = (end_x - start_x) * (y - start_y) - (end_y - start_y) * (x - start_x)
        return int(cross > PLAN_TOLERANCE) - int(cross < -PLAN_TOLERANCE)

    for first_start, first_end, second_start, second_end in zip(a, b, c, d, strict=True):
        if (max(first_start, first_end) + PLAN_TOLERANCE < min(second_start, second_end)
                or max(second_start, second_end) + PLAN_TOLERANCE < min(first_start, first_end)):
            return False
    return side(a, b, c) * side(a, b, d) <= 0 and side(c, d, a) * side(c, d, b) <= 0


def wall_boxes(wall, height):
    name = wall["name"]
    x, y = coordinates(wall["start"], 2)
    end_x, end_y = coordinates(wall["end"], 2)
    dx, dy = end_x - x, end_y - y
    length, thickness = math.hypot(dx, dy), number(wall["thickness"])
    if length <= 0 or thickness <= 0:
        raise ValueError(f"{name}: wall needs positive length and thickness")
    angle = math.atan2(dy, dx)

    def piece(label, start, end, bottom, top):
        fraction = (start + end) / (2 * length)
        return Box(f"{name} {label}", (x + fraction * dx, y + fraction * dy, (bottom + top) / 2),
                   (end - start, thickness, top - bottom), angle, bottom > 0 or top < height)

    openings = [coordinates(opening, 4) for opening in wall.get("openings", [])]
    cursor = 0.0
    for index, (offset, width, sill, head) in enumerate(sorted(openings), 1):
        end = offset + width
        if abs(cursor - offset) <= PLAN_TOLERANCE:
            offset = cursor
        if abs(length - end) <= PLAN_TOLERANCE:
            end = length
        if not cursor <= offset < end <= length or not 0 <= sill < head <= height:
            raise ValueError(f"{name}: opening {index} overlaps or is outside the wall")
        if cursor < offset:
            yield piece(f"span {index}", cursor, offset, 0, height)
        if sill > 0:
            yield piece(f"sill {index}", offset, end, 0, sill)
        if head < height:
            yield piece(f"lintel {index}", offset, end, head, height)
        cursor = end
    if cursor < length:
        yield piece("end span", cursor, length, 0, height)


def plaza_edge_height(edge, x):
    start, end = next((start, end) for start, end in pairwise(edge) if start[0] <= x <= end[0])
    return start[1] + (end[1] - start[1]) * (x - start[0]) / (end[0] - start[0])


def validate_plaza(plaza, rooms, walls, furniture, route):
    if not isinstance(plaza, dict) or len(rooms) != 1 or walls or furniture:
        raise ValueError("a plaza needs one rectangular extent and uses tree pits, gardens and benches")
    _, points = rooms[0]
    width, depth = (max(point[axis] for point in points) for axis in (0, 1))
    if not (4 <= width <= 80 and 4 <= depth <= 80
            and set(points) == {(0, 0), (width, 0), (width, depth), (0, depth)}):
        raise ValueError("a plaza extent must be a rectangle, 4 to 80 metres per side, with its corner at the origin")
    shore, paving = ([coordinates(point, 2) for point in plaza[key]] for key in ("shore", "paving_edge"))
    stations = [point[0] for point in shore]
    if (len(stations) < 2 or stations[0] != 0 or stations[-1] != width
            or any(a >= b for a, b in pairwise(stations)) or stations != [point[0] for point in paving]):
        raise ValueError("shore and paving need matching cross-sections across the full plaza width")
    walk_width = number(plaza["walk_width"])
    if walk_width < .8 or any(sea < 1.15 or land < sea + .5 or land + walk_width + .6 > depth
                               for (_, sea), (_, land) in zip(shore, paving, strict=True)):
        raise ValueError("leave room for the sea, beach, continuous promenade and seating area")
    obstacles = []
    for group, items in (("tree pit", plaza["tree_pits"]), ("garden", plaza.get("gardens", [])),
                         ("bench", plaza["benches"])):
        if not isinstance(items, list):
            raise ValueError(f"plaza {group} entries must be a list")
        for index, item in enumerate(items, 1):
            x, y = coordinates(item["center"], 2)
            angle = 0
            if group == "tree pit":
                height, pit = number(item["height"]), number(item["size"])
                if not (1 <= height <= 12 and .3 <= pit <= 8):
                    raise ValueError("plaza trees need a height of 1 to 12 metres and a positive tree pit")
                across = max(pit, height * .53)
                size = across, across, height
            elif group == "garden":
                w, d = coordinates(item["size"], 2)
                if min(w, d) < .3:
                    raise ValueError("a plaza garden needs at least .3 metres in both directions")
                size = w, d, .33
            else:
                angle = math.radians(number(item["angle"]))
                size = 1.78, .56, .95
            box = Box(f"{group} {index}", (x, y, size[2] / 2), size, angle)
            (left, front), (right, back) = box.bounds_xy()
            if not (0 <= left < right <= width and 0 <= front < back <= depth):
                raise ValueError(f"{box.name} must stay inside the paved side of the plaza")
            crossed_stations = [value for value in stations if left < value < right]
            if front < max(plaza_edge_height(paving, value) for value in (left, *crossed_stations, right)):
                raise ValueError(f"{box.name} must stay inside the paved side of the plaza")
            obstacles.append(box)
    for _, (x, y, z), _ in route:
        # Leave clearance for the 5 cm near plane over the raised paving.
        if z < .08 or not 0 <= x <= width or not plaza_edge_height(paving, x) + .08 <= y <= depth:
            raise ValueError("plaza walkthrough waypoints must stay on the paved side")
    for index, (first, last) in enumerate(pairwise(route), 1):
        x1, y1, _ = first[1]
        x2, y2, _ = last[1]
        for x in stations:
            if min(x1, x2) < x < max(x1, x2):
                y = y1 + (y2 - y1) * (x - x1) / (x2 - x1)
                if y < plaza_edge_height(paving, x) + .08:
                    raise ValueError(f"walkthrough segment {index} leaves the plaza paving")
        hit = next((box.name for box in obstacles if box.blocks(first[1], last[1])), None)
        if hit:
            raise ValueError(f"walkthrough segment {index} crosses {hit}")


def parse_plan(plan):
    rooms, walls = [], []
    outdoor = "plaza" in plan
    height = number(plan["wall_height"])
    if height <= 0:
        raise ValueError("wall_height must be positive")
    for room in plan["rooms"]:
        points = [coordinates(point, 2) for point in room["outline"]]
        edges = list(zip(points, points[1:] + points[:1], strict=True))
        area = sum(x * v - u * y for (x, y), (u, v) in edges)
        if len(points) < 3 or len(set(points)) != len(points) or abs(area) < PLAN_TOLERANCE:
            raise ValueError(f"{room['name']}: floor needs a polygon with distinct corners and nonzero area")
        for index, (start, end) in enumerate(edges):
            for other_start, other_end in edges[index + 2 : -1 if index == 0 else None]:
                if segments_intersect(start, end, other_start, other_end):
                    raise ValueError(f"{room['name']}: floor polygon crosses itself")
        rooms.append((room["name"], points if area > 0 else points[::-1]))
    if not rooms or (not plan["walls"] and not outdoor):
        raise ValueError("the plan needs at least one room and wall")
    for wall in plan["walls"]:
        walls.extend(wall_boxes(wall, height))

    furniture = []
    for item in plan.get("furniture", []):
        x, y = coordinates(item["center"], 2)
        size = coordinates(item["size"], 3)
        if min(size) <= 0:
            raise ValueError(f"{item['name']}: furniture dimensions must be positive")
        furniture.append(Box(item["name"], (x, y, size[2] / 2), size,
                             math.radians(number(item.get("angle", 0)))))

    route = []
    for waypoint in plan.get("walkthrough", []):
        position = coordinates(waypoint["position"], 3)
        target = coordinates(waypoint["look_at"], 3)
        seconds = number(waypoint["time"])
        frame = WALK_START + round(seconds * FPS)
        if position[2] <= 0 or math.dist(position[:2], target[:2]) < 0.001:
            raise ValueError("walkthrough needs an above-floor camera and a horizontal viewing direction")
        if (not route and seconds != 0) or (route and frame <= route[-1][0]):
            raise ValueError("walkthrough times must start at zero and increase by at least one frame")
        route.append((frame, position, target))
    if len(route) == 1:
        raise ValueError("walkthrough needs at least two waypoints")
    for index, (first, last) in enumerate(pairwise(route), 1):
        obstacle = next((box.name for box in walls + furniture if box.blocks(first[1], last[1])), None)
        if obstacle is not None:
            raise ValueError(f"walkthrough segment {index} crosses {obstacle}")
    if outdoor:
        validate_plaza(plan["plaza"], rooms, plan["walls"], furniture, route)
    return rooms, walls, furniture, route


def write_review(out, style_label=None, *, keep_thumbnails=False, outdoor=False):
    import bpy

    figures = []
    shots = [("plan", "Site plan" if outdoor else "Plan and openings"), ("overview", "Assembled scene")]
    if style_label and (out / "walk-01.png").exists():
        shots.append(("walk-01", "First waterfront view" if outdoor else "First interior view"))
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        for filename, caption in shots:
            image = bpy.data.images.load(str(out / f"{filename}.png"), check_existing=False)
            try:
                scale = min(1, 420 / max(image.size))
                image.scale(*(max(1, round(side * scale)) for side in image.size))
                thumbnail = Path(scratch) / f"{filename}.jpg"
                image.file_format = "JPEG"
                image.save(filepath=str(thumbnail))
                jpeg = thumbnail.read_bytes()
                if keep_thumbnails:
                    (out / f"{filename}-preview.jpg").write_bytes(jpeg)
                encoded = base64.b64encode(jpeg).decode("ascii")
            finally:
                bpy.data.images.remove(image)
            figures.append(f'<figure><img src="data:image/jpeg;base64,{encoded}" alt="{caption}">'
                           f'<figcaption>{caption}</figcaption></figure>')

    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Floor plan review</title>
<style>
  body {{margin:0 auto; max-width:70rem; padding:1.5rem; font:1rem system-ui, sans-serif;
         background:#f7f5ef; color:#232725}}
  h1 {{font-size:1.6rem; margin:0 0 1rem}}
  section {{display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,22rem),1fr)); gap:1rem}}
  figure {{margin:0; background:#fff; border:1px solid #dedbd2; border-radius:.5rem; overflow:hidden}}
  img {{display:block; width:100%; height:auto}}
  figcaption {{padding:.75rem 1rem; font-weight:600}}
</style>
</head>
<body><main><h1>{style_label or 'Floor plan review'}</h1><section>{''.join(figures)}</section></main></body>
</html>
"""
    (out / "review.html").write_text(html, encoding="utf-8")


def build_scene(plan, out, size, samples, film, *, raw_plan=None, style="blockout", keep_thumbnails=False):
    import bpy
    from mathutils import Vector

    rooms, walls, furniture, route = plan
    plaza = raw_plan.get("plaza") if raw_plan else None
    plaza_model = None
    coastal = None
    styles = json.loads(STYLES_FILE.read_text(encoding="utf-8"))
    preset = styles[style]
    linework = style == "colored-linework"
    if linework or style == "manly-coastal" or plaza:
        coastal = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name("manly_coastal.py"))))
    if plaza:
        plaza_model = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name("coastal_plaza.py"))))
    scene = bpy.context.scene
    for obj in list(scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.orphans_purge(do_recursive=True)
    scene.unit_settings.system = "METRIC"
    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x, scene.render.resolution_y = size
    scene.render.resolution_percentage = 100
    scene.render.fps = FPS
    scene.render.fps_base = 1.0
    scene.world.color = (0.25, 0.25, 0.25)
    bpy.context.preferences.edit.keyframe_new_interpolation_type = "LINEAR"

    floor_angle = walls[0].angle if walls else 0
    groups = {}
    materials = {}
    if coastal:
        coastal_palette = styles["manly-coastal"]["palette"]
        materials = coastal.make_materials(coastal_palette, floor_angle)
    for name, color in COLORS.items():
        group = groups[name] = bpy.data.collections.new(name)
        scene.collection.children.link(group)
        if coastal:
            continue
        material = materials[name] = bpy.data.materials.new(name)
        material.diffuse_color = color
        if bpy.app.version < (5, 0, 0):
            material.use_nodes = True
        surface = material.node_tree.nodes.get("Principled BSDF")
        surface.inputs["Base Color"].default_value = color
        surface.inputs["Roughness"].default_value = 0.65

    for name, points in (() if plaza else rooms):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(x, y, 0) for x, y in points], [], [tuple(range(len(points)))])
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        groups["Floors"].objects.link(obj)
        obj.data.materials.append(materials["Floors"])

    trim = bpy.data.collections.new("Sills and lintels")
    groups["Walls"].children.link(trim)
    drop_height = 1.25

    def animate_drop(obj, first, last):
        for piece in (obj, *obj.children):
            piece.hide_render = piece.hide_viewport = True
            piece.keyframe_insert(data_path="hide_render", frame=first - 1)
            piece.keyframe_insert(data_path="hide_viewport", frame=first - 1)
            piece.hide_render = piece.hide_viewport = False
            piece.keyframe_insert(data_path="hide_render", frame=first)
            piece.keyframe_insert(data_path="hide_viewport", frame=first)
        assembled_z = obj.location.z
        obj.location.z = assembled_z + drop_height
        obj.keyframe_insert(data_path="location", frame=first)
        obj.location.z = assembled_z
        obj.keyframe_insert(data_path="location", frame=last)

    for group_name, boxes, first, last in (("Walls", walls, 5, 25), ("Furniture", furniture, 25, 43)):
        for box in boxes:
            if coastal and group_name == "Furniture":
                animate_drop(coastal.furniture(box, groups[group_name], materials), first, last)
                continue
            bpy.ops.mesh.primitive_cube_add(size=1, location=box.center)
            obj = bpy.context.object
            obj.name, obj.scale, obj.rotation_euler.z = box.name, box.size, box.angle
            if coastal:
                bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
            for collection in list(obj.users_collection):
                collection.objects.unlink(obj)
            (trim if box.opening_trim else groups[group_name]).objects.link(obj)
            obj.data.materials.append(materials[group_name])
            animate_drop(obj, first, last)

    footprint = [point for _, points in rooms for point in points]
    for box in walls + furniture:
        footprint.extend(box.bounds_xy())
    xs, ys = zip(*footprint, strict=True)
    center = Vector(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, 0))
    width, depth = max(xs) - min(xs), max(ys) - min(ys)
    top = (max((tree["height"] for tree in plaza["tree_pits"]), default=.95) if plaza
           else max((box.center[2] + box.size[2] / 2 for box in walls + furniture), default=0) + drop_height)
    span = max(width, depth, top)
    aspect = size[0] / size[1]

    def camera(name, position, target):
        data = bpy.data.cameras.new(name)
        obj = bpy.data.objects.new(name, data)
        scene.collection.objects.link(obj)
        obj.location = position
        obj.rotation_euler = (Vector(target) - obj.location).to_track_quat("-Z", "Y").to_euler()
        data.clip_start = 0.05
        data.clip_end = max(1000, span * 4)
        return obj

    def frame_ortho(camera_obj, horizontal, vertical):
        camera_obj.data.type = "ORTHO"
        margin = 1.055 if plaza else 1.12
        camera_obj.data.ortho_scale = max(horizontal * max(1, 1 / aspect), vertical * max(1, aspect)) * margin

    plan_camera = camera("Plan", center + Vector((0, 0, span * 2)), center)
    plan_camera.rotation_euler = (0, 0, 0)
    frame_ortho(plan_camera, width, depth)
    focus = center + Vector((0, 0, top / (4.6 if plaza else 2)))
    view = ((span * .69, span * -1.17, span * 1.04) if plaza else (span, -span, span * 1.2))
    overview = camera("Overview", focus + Vector(view), focus)
    bottom = plaza_model.PLINTH_BOTTOM if plaza else 0
    right, up, _ = overview.rotation_euler.to_matrix().col

    def frame_overview(camera_obj, ceiling):
        corners = [Vector(point) - focus for point in product(
            (min(xs), max(xs)), (min(ys), max(ys)), (bottom, ceiling))]
        frame_ortho(camera_obj, 2 * max(abs(right.dot(point)) for point in corners),
                    2 * max(abs(up.dot(point)) for point in corners))

    frame_overview(overview, top)
    assembly_camera = overview
    if plaza:
        assembly_camera = camera("Assembly overview", overview.location, focus)
        frame_overview(assembly_camera, top + drop_height)
    assembly = scene.timeline_markers.new("Assembly", frame=1)
    assembly.camera = assembly_camera
    stills = scene.timeline_markers.new("Assembled overview", frame=WALK_START - 1) if plaza else assembly
    stills.camera = overview
    scene.camera, scene.frame_start, scene.frame_end = overview, 1, WALK_START - 1

    sun = bpy.data.objects.new("Daylight", bpy.data.lights.new("Daylight", "SUN"))
    scene.collection.objects.link(sun)
    sun.data.energy, sun.rotation_euler = 2.0, (0.48, -0.62, -0.45)
    style_trim = None
    ink = None
    if coastal:
        def camera_clear(position, size, angle):
            piece = Box("Aperture trim", position, size, angle)
            return not any(piece.blocks(start[1], end[1]) for start, end in pairwise(route))

        if linework:
            ink = runpy.run_path(str(Path(__file__).with_name("colored_linework.py")))
            opening_material = ink["apply"](scene, materials, preset["palette"], coastal.linear_color,
                                            floor_angle, center, span)
            trim_materials = {"oak": opening_material}
        else:
            if style == "manly-coastal":
                coastal.daylight(scene, sun, center, span)
            trim_materials = materials
        if plaza:
            plaza_model.build(scene, rooms[0][1], plaza, coastal, ink, preset.get("palette"), animate_drop,
                              blockout=style == "blockout")
            for obj in scene.objects:
                if obj.get("floor_plan_render_underlay"):
                    obj.location.z = bottom - .025
        else:
            style_trim = coastal.trim_openings(scene, raw_plan, trim_materials, animate_drop, camera_clear)
            coastal.decorate(scene, rooms, walls, furniture, route, raw_plan["wall_height"], materials,
                            style_trim, animate_drop, WALK_START)
    style_label = preset["label"] if style != "blockout" else None
    if style_label:
        scene["Floor Plan Style"] = preset["label"]

    if route:
        walk = camera("Walkthrough", route[0][1], route[0][2])
        walk.data.lens = 22
        previous = walk.rotation_euler.copy()
        for frame, position, target in route:
            walk.location = position
            walk.rotation_euler = (Vector(target) - walk.location).to_track_quat("-Z", "Y").to_euler(
                "XYZ", previous)
            previous = walk.rotation_euler.copy()
            walk.keyframe_insert(data_path="location", frame=frame)
            walk.keyframe_insert(data_path="rotation_euler", frame=frame)
        scene.timeline_markers.new("Walkthrough", frame=WALK_START).camera = walk
        scene.frame_end = route[-1][0]

    scene.render.image_settings.file_format = "PNG"
    # The plan view shows both door and window apertures. Keep their solids in the editable scene.
    trim_layer = bpy.context.view_layer.layer_collection.children[groups["Walls"].name].children[trim.name]
    trim_layer.exclude = True
    if style_trim:
        style_trim.exclude = True
    stills.camera = plan_camera
    scene.frame_set(WALK_START - 1)
    scene.render.filepath = str(out / "plan.png")
    bpy.ops.render.render(write_still=True)
    trim_layer.exclude = False
    if style_trim:
        style_trim.exclude = False
    stills.camera = overview
    for name, frame in [("overview", WALK_START - 1)] + [
        (f"walk-{index:02d}", point[0]) for index, point in enumerate(route, 1)
    ]:
        scene.frame_set(frame)
        scene.render.filepath = str(out / f"{name}.png")
        bpy.ops.render.render(write_still=True)

    write_review(out, style_label, keep_thumbnails=keep_thumbnails, outdoor=bool(plaza))
    # Open on the assembled scene with still output so the 3D Studio render path can reuse it.
    scene.frame_set(WALK_START - 1)
    scene.render.filepath = "//frame-"
    bpy.ops.wm.save_as_mainfile(filepath=str(out / "floor-plan.blend"))
    if film:
        if plaza:
            # Keep the wider assembly camera through the cut to the walkway.
            scene.timeline_markers.remove(stills)
        if bpy.app.version >= (5, 0, 0):
            scene.render.image_settings.media_type = "VIDEO"
        scene.render.image_settings.file_format = "FFMPEG"
        scene.render.ffmpeg.format = "MPEG4"
        scene.render.ffmpeg.codec = "H264"
        scene.render.filepath = "//walkthrough-"
        bpy.ops.render.render(animation=True)
    (out / "shots.json").write_text(json.dumps({
        "fps": FPS,
        "frames": scene.frame_end,
        "assembly_frames": WALK_START - 1,
        "interior_start": WALK_START - 1 if route else None,
        "style": style,
    }), encoding="utf-8")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="measured plan in JSON")
    parser.add_argument("--out", type=Path, required=True, help="directory for this render")
    parser.add_argument("--size", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--samples", type=int, default=12, help="Cycles samples per frame")
    parser.add_argument("--film", action="store_true", help="also render the MP4 animation")
    parser.add_argument("--review-thumbnails", action="store_true", help="save the embedded review thumbnails as JPEG files")
    parser.add_argument("--style", choices=json.loads(STYLES_FILE.read_text(encoding="utf-8")), default="blockout")
    args = parser.parse_args(argv)
    if (args.size is not None and any(value < 16 or value % 2 for value in args.size)) or args.samples < 1:
        parser.error("render dimensions must be even and at least 16, and samples must be positive")
    try:
        source = args.plan.read_text(encoding="utf-8-sig")
        raw_plan = json.loads(source)
        plan = parse_plan(raw_plan)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(f"invalid floor plan: {exc}")
    if args.size is None:
        large = args.style == "colored-linework" or ("plaza" in raw_plan and args.film)
        args.size = (1280, 720) if large else (640, 360)
    out = args.out.resolve()
    try:
        out.mkdir(parents=True)
    except FileExistsError:
        parser.error(f"choose a new output directory: {out}")
    except OSError as exc:
        parser.error(f"cannot create output directory: {exc}")
    (out / "plan.json").write_text(source, encoding="utf-8")
    build_scene(plan, out, args.size, args.samples, args.film, raw_plan=raw_plan, style=args.style,
                keep_thumbnails=args.review_thumbnails)


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:])
