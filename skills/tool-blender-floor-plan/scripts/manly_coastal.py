"""Materials, furnishings and daylight for the Manly Coastal Blender preset."""

import math

import bpy
from mathutils import Vector


def linear_color(hexcode):
    channels = (int(hexcode[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return tuple(v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels)


def material(name, hue, roughness, *, scale=0, grain=(1, 1, 1), bump=.001, shade=.63, world=False):
    mat = bpy.data.materials.new(name)
    if bpy.app.version < (5, 0, 0):
        mat.use_nodes = True
    rgba = (*linear_color(hue), 1)
    mat.diffuse_color = rgba
    tree = mat.node_tree
    surface = tree.nodes.get("Principled BSDF")
    surface.inputs["Base Color"].default_value = rgba
    surface.inputs["Roughness"].default_value = roughness
    if not scale:
        return mat

    position = (tree.nodes.new("ShaderNodeNewGeometry").outputs["Position"] if world
                else tree.nodes.new("ShaderNodeTexCoord").outputs["Object"])
    stretch = tree.nodes.new("ShaderNodeVectorMath")
    stretch.operation = "MULTIPLY"
    stretch.inputs[1].default_value = grain
    noise = tree.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = scale
    ramp = tree.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = .14
    ramp.color_ramp.elements[0].color = tuple(channel * shade for channel in rgba[:3]) + (1,)
    ramp.color_ramp.elements[1].position = .85
    ramp.color_ramp.elements[1].color = rgba
    relief = tree.nodes.new("ShaderNodeBump")
    relief.inputs["Strength"].default_value = .30
    relief.inputs["Distance"].default_value = bump
    for start, end in ((position, stretch.inputs[0]), (stretch.outputs[0], noise.inputs["Vector"]),
                       (noise.outputs["Fac"], ramp.inputs[0]), (ramp.outputs["Color"], surface.inputs["Base Color"]),
                       (noise.outputs["Fac"], relief.inputs["Height"]), (relief.outputs[0], surface.inputs["Normal"])):
        tree.links.new(start, end)
    return mat


def floorboards(mat, angle):
    """Staggered joints in material space keep the measured floor polygons intact."""
    tree = mat.node_tree

    def calc(operation, a, b):
        node = tree.nodes.new("ShaderNodeMath")
        node.operation = operation
        for socket, value in zip(node.inputs, (a, b), strict=False):
            if isinstance(value, (float, int)):
                socket.default_value = value
            else:
                tree.links.new(value, socket)
        return node.outputs[0]

    position = tree.nodes.get("Geometry")
    turn = tree.nodes.new("ShaderNodeVectorRotate")
    turn.inputs["Axis"].default_value = (0, 0, 1)
    turn.inputs["Angle"].default_value = -angle
    axes = tree.nodes.new("ShaderNodeSeparateXYZ")
    tree.links.new(position.outputs["Position"], turn.inputs["Vector"])
    tree.links.new(turn.outputs[0], axes.inputs[0])
    tree.links.new(turn.outputs[0], tree.nodes.get("Vector Math").inputs[0])
    x = calc("DIVIDE", axes.outputs["X"], .16)
    row = calc("FLOOR", x, 0)
    offset_y = calc("ADD", axes.outputs["Y"], calc("MULTIPLY", row, .46))
    edge = calc("LESS_THAN", calc("FRACT", x, 0), .018)
    end = calc("LESS_THAN", calc("FRACT", calc("DIVIDE", offset_y, 1.25), 0), .0024)
    joint = calc("MAXIMUM", edge, end)
    surface = tree.nodes.get("Principled BSDF")
    base = surface.inputs["Base Color"].links[0].from_socket
    mix = tree.nodes.new("ShaderNodeMixRGB")
    tree.links.new(joint, mix.inputs[0])
    tree.links.new(base, mix.inputs[1])
    mix.inputs[2].default_value = (*linear_color("775C46"), 1)
    tree.links.new(mix.outputs[0], surface.inputs["Base Color"])
    return mat


def make_materials(palette, floor_angle):
    return {
        "Floors": floorboards(material("Manly Coastal / White oak boards", palette["oak"], .47,
                                       scale=7, grain=(23, .66, 4), bump=.0005, world=True), floor_angle),
        "Walls": material("Manly Coastal / Limewash", palette["limewash"], .84, scale=28, bump=.0007, shade=.86),
        "oak": material("Manly Coastal / Oak joinery", palette["oak"], .45, scale=8, grain=(15, 1, 4)),
        "linen": material("Manly Coastal / Linen", palette["linen"], .88, scale=340, bump=.0004),
        "blue": material("Manly Coastal / Indigo linen", palette["indigo"], .85, scale=310, bump=.0004),
        "clay": material("Manly Coastal / Terracotta", palette["terracotta"], .67, scale=120),
        "green": material("Manly Coastal / Eucalyptus", palette["eucalyptus"], .44),
        "stone": material("Manly Coastal / Travertine", palette["travertine"], .61,
                          scale=17, grain=(1, 7, 2)),
        "brass": material("Manly Coastal / Brushed brass", palette["brass"], .32),
    }


def part(root, collection, label, position, size, mat, roundness, *, oval=False):
    # Use operator-built meshes so bevel widths are in metres and the pieces stay editable.
    if oval:
        bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=.5, depth=1)
    else:
        bpy.ops.mesh.primitive_cube_add(size=1)
    obj = bpy.context.object
    obj.name = f"{root.name} / {label}"
    obj.dimensions = size
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    for parent in list(obj.users_collection):
        parent.objects.unlink(obj)
    collection.objects.link(obj)
    obj.parent = root
    obj.location = position
    obj.data.materials.append(mat)
    bevel = obj.modifiers.new("Rounded edges", "BEVEL")
    bevel.width = min(min(size) * .45, roundness)
    bevel.segments = 4
    obj.modifiers.new("Surface normals", "WEIGHTED_NORMAL")
    if oval:
        for polygon in obj.data.polygons:
            polygon.use_smooth = len(polygon.vertices) == 4
    return obj


def furniture(box, collection, mats):
    """Build furniture within the authored footprint, with its origin at the plan centre."""
    w, d, h = box.size
    root = bpy.data.objects.new(box.name, None)
    collection.objects.link(root)
    root.location = box.center
    root.rotation_euler.z = box.angle
    root.empty_display_size = min(box.size) / 3

    def add(label, x, y, z, width, depth, height, surface, radius=.035, **kwargs):
        return part(root, collection, label, (x * w, y * d, (z - .5) * h),
                    (width * w, depth * d, height * h), mats[surface], radius, **kwargs)

    kind = set(box.name.casefold().split())
    if kind & {"sofa", "couch"}:
        add("Oak plinth", 0, 0, .09, 1, .95, .16, "oak")
        add("Linen base", 0, 0, .24, 1, 1, .20, "linen")
        add("Back", 0, .38, .61, 1, .24, .78, "linen", .065)
        for x in (-.445, .445):
            add("Arm", x, -.04, .52, .11, .92, .42, "linen", .06)
        for x, surface in ((-.21, "blue"), (.21, "clay")):
            add("Seat cushion", x, -.09, .41, .41, .74, .19, "linen", .055)
            add("Back cushion", x, .23, .75, .41, .18, .44, "linen", .055)
            cushion = add("Accent cushion", x * 1.4, .10, .69, .16, .17, .40, surface, .055)
            tilt = min(.23, .11 * w / (.20 * h), .10 * h / (.08 * w))
            cushion.rotation_euler.y = tilt if x < 0 else -tilt
    elif "desk" in kind or "table" in kind:
        if "coffee" in kind:
            add("Pedestal", 0, 0, .43, .50, .68, .86, "stone", .035, oval=True)
            add("Travertine top", 0, 0, .92, 1, 1, .16, "stone", .033, oval=True)
        else:
            add("Oak top", 0, 0, .95, 1, 1, .10, "oak")
            for x in (-.42, .42):
                for y in (-.40, .40):
                    add("Leg", x, y, .45, .067, .096, .90, "oak", .012)
            if "desk" in kind:
                add("Eucalyptus drawer", .23, 0, .79, .43, .88, .21, "green")
                add("Drawer pull", .23, -.462, .79, .15, .044, .026, "brass", .006)
    elif "chair" in kind:
        for x in (-.40, .40):
            for y in (-.39, .39):
                add("Leg", x, y, .24, .10, .10, .48, "oak", .009)
            add("Back upright", x, .40, .73, .10, .10, .49, "oak", .008)
        add("Linen seat", 0, -.04, .50, 1, .92, .087, "blue", .038)
        add("Backrest", 0, .40, .90, .86, .16, .20, "linen", .038)
    else:
        add("Cabinet", 0, 0, .48, 1, 1, .96, "green")
        add("Oak top", 0, 0, .97, 1, 1, .06, "oak")
    return root


def trim_openings(scene, plan, mats, animate, camera_clear):
    """Fit trim within each measured opening. Keep it grouped with the animated walls."""
    collection = bpy.data.collections.new("Coastal / Aperture trim")
    scene.collection.children.link(collection)
    for wall in plan["walls"]:
        sx, sy = wall["start"]
        ex, ey = wall["end"]
        length = math.hypot(ex - sx, ey - sy)
        ux, uy = (ex - sx) / length, (ey - sy) / length
        for i, (offset, width, sill, head) in enumerate(wall.get("openings", []), 1):
            height = head - sill
            depth = wall["thickness"]
            edge = min(.032, width * .08, height * .08)
            distance = offset + width / 2
            root = bpy.data.objects.new(f"{wall['name']} opening {i}", None)
            collection.objects.link(root)
            root.location = (sx + ux * distance, sy + uy * distance, sill)
            root.rotation_euler.z = math.atan2(uy, ux)

            jamb = (width - edge) / 2
            rail = (width - 2 * edge, depth, edge)
            pieces = [
                ("Oak jamb", -jamb, height / 2, (edge, depth, height), .004),
                ("Oak jamb", jamb, height / 2, (edge, depth, height), .004),
                ("Oak head", 0, height - edge / 2, rail, .004),
            ]
            if sill > 0:
                pieces.extend([
                    ("Window ledge", 0, edge / 2, rail, .004),
                    ("Window mullion", 0, height / 2, (edge * .75, min(depth, .04), height - 2 * edge), .003),
                ])
            for label, x, z, size, bevel in pieces:
                location = root.location + Vector((ux * x, uy * x, z))
                if camera_clear(tuple(location), size, root.rotation_euler.z):
                    part(root, collection, label, (x, 0, z), size, mats["oak"], bevel)
            animate(root, 5, 25)
    return bpy.context.view_layer.layer_collection.children[collection.name]


def decorate(scene, rooms, walls, furnishings, route, height, mats, trim_layer, animate, interior_frame):
    """Dress an existing furniture group while keeping the original shell editable."""
    collection = trim_layer.collection
    for sofa in furnishings:
        if not set(sofa.name.casefold().split()) & {"sofa", "couch"}:
            continue
        back = Vector((-math.sin(sofa.angle), math.cos(sofa.angle)))
        center = Vector(sofa.center[:2])
        for wall in walls:
            along = Vector((math.cos(wall.angle), math.sin(wall.angle)))
            normal = Vector((-along.y, along.x))
            offset = Vector(wall.center[:2]) - center
            gap = offset.dot(back) - wall.size[1] / 2
            width = min(sofa.size[0] * .30, .54, height * .45)
            if (wall.opening_trim or abs(normal.dot(back)) < .999 or not sofa.size[1] / 2 <= gap <= 1.1
                    or abs(offset.dot(along)) + width * 1.25 > wall.size[0] / 2):
                continue
            position = center + back * (gap - .024)
            root = bpy.data.objects.new("Coastal / Framed prints", None)
            collection.objects.link(root)
            root.location = (*position, height * .64)
            root.rotation_euler.z = sofa.angle
            for x in (-width * .60, width * .60):
                part(root, collection, "Frame", (x, 0, 0), (width, .034, width * 1.12), mats["oak"], .009)
                part(root, collection, "Paper", (x, -.019, 0), (width * .90, .008, width), mats["linen"], .002)
                for i, color in enumerate(("blue", "stone", "clay")):
                    print_part = part(root, collection, "Printed shape",
                                      (x + width * (.035 * i), -.024 - i * .001, width * (i * .145 - .18)),
                                      (width * (.69 - .10 * i), width * .29, .004), mats[color], .001, oval=True)
                    print_part.rotation_euler.x = math.pi / 2
            animate(root, 5, 25)
            break

    eye_level = max((position[2] for _, position, _ in route), default=1.65)
    if height >= eye_level + .60:
        for table in furnishings:
            if not {"coffee", "table"} <= set(table.name.casefold().split()):
                continue
            _pendant(collection, table.center[:2], height, mats, animate)

    # Interior ceilings follow the floor polygons. They appear on the camera cut,
    # so the assembled overview stays a cutaway.
    if not route or eye_level >= height:
        return
    ceiling_group = bpy.data.collections.new("Coastal / Ceiling")
    scene.collection.children.link(ceiling_group)
    for name, points in rooms:
        mesh = bpy.data.meshes.new(f"{name} ceiling")
        mesh.from_pydata([(x, y, height) for x, y in points], [], [tuple(reversed(range(len(points))))])
        obj = bpy.data.objects.new(mesh.name, mesh)
        ceiling_group.objects.link(obj)
        mesh.materials.append(mats["Walls"])
        obj.visible_shadow = False
        obj.hide_render = obj.hide_viewport = True
        obj.keyframe_insert(data_path="hide_render", frame=interior_frame - 1)
        obj.keyframe_insert(data_path="hide_viewport", frame=interior_frame - 1)
        obj.hide_render = obj.hide_viewport = False
        obj.keyframe_insert(data_path="hide_render", frame=interior_frame)
        obj.keyframe_insert(data_path="hide_viewport", frame=interior_frame)


def _pendant(collection, position, height, mats, animate):
    root = bpy.data.objects.new("Coastal / Woven pendant", None)
    collection.objects.link(root)
    root.location = (*position, height - .43)
    profile = ((.23, 0), (.23, .016), (.21, .062), (.15, .125), (.045, .181))
    sides = 48
    angles = [i * math.tau / sides for i in range(sides)]
    vertices = [(r * math.cos(a), r * math.sin(a), z) for r, z in profile for a in angles]
    faces = [(j * sides + i, j * sides + (i + 1) % sides,
              (j + 1) * sides + (i + 1) % sides, (j + 1) * sides + i)
             for j in range(len(profile) - 1) for i in range(sides)]
    mesh = bpy.data.meshes.new("Woven shade")
    mesh.from_pydata(vertices, [], faces)
    shade = bpy.data.objects.new(mesh.name, mesh)
    collection.objects.link(shade)
    shade.parent = root
    mesh.materials.append(mats["oak"])
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    shade.modifiers.new("Shade thickness", "SOLIDIFY").thickness = .004
    part(root, collection, "Cable", (0, 0, .30), (.014, .014, .26), mats["brass"], .002, oval=True)
    animate(root, 25, 43)


def daylight(scene, sun, center, span):
    """Soft neutral fill and a warmer late-afternoon sun."""
    if bpy.app.version < (5, 0, 0):
        scene.world.use_nodes = True
    bg = scene.world.node_tree.nodes.get("Background")
    bg.inputs["Color"].default_value = (*linear_color("C9E0F4"), 1)
    bg.inputs["Strength"].default_value = .46
    sun.data.energy = 1.65
    sun.data.angle = math.radians(7)
    sun.data.color = (1, .86, .72)
    sun.rotation_euler = (math.radians(37), math.radians(-29), math.radians(-28))
    light = bpy.data.lights.new("Manly Coastal / Bounced daylight", "AREA")
    light.energy = 20 * span * span  # constant illumination as the plan extents grow
    light.shape, light.size = "DISK", span * 1.2
    light.color = (1, .94, .84)
    obj = bpy.data.objects.new(light.name, light)
    scene.collection.objects.link(obj)
    obj.location = center + Vector((-span / 3, -span / 4, span * 1.25))
    obj.rotation_euler = (center - obj.location).to_track_quat("-Z", "Y").to_euler()
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = .26
