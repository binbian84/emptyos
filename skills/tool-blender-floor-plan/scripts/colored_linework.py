"""Matte watercolor, contact shadows and light ink for a fitted floor plan."""

import bpy


def _input(tree, value, socket):
    if isinstance(value, bpy.types.NodeSocket):
        tree.links.new(value, socket)
    else:
        socket.default_value = value


def _math(tree, operation, left, right):
    node = tree.nodes.new("ShaderNodeMath")
    node.operation = operation
    _input(tree, left, node.inputs[0])
    _input(tree, right, node.inputs[1])
    return node.outputs[0]


def _vector(tree, operation, coordinates, factors):
    node = tree.nodes.new("ShaderNodeVectorMath")
    node.operation = operation
    tree.links.new(coordinates, node.inputs[0])
    node.inputs[1].default_value = factors
    return node.outputs["Value" if operation == "DOT_PRODUCT" else "Vector"]


def _noise(tree, coordinates, scale, detail):
    node = tree.nodes.new("ShaderNodeTexNoise")
    node.noise_dimensions = "2D"
    tree.links.new(coordinates, node.inputs["Vector"])
    node.inputs["Scale"].default_value = scale
    node.inputs["Detail"].default_value = detail
    return node.outputs["Fac"]


def _mix(tree, amount, first, second):
    node = tree.nodes.new("ShaderNodeMixRGB")
    for value, socket in zip((amount, first, second), node.inputs, strict=True):
        _input(tree, value, socket)
    return node.outputs[0]


def _smooth_range(tree, value, source, target):
    contrast = tree.nodes.new("ShaderNodeMapRange")
    contrast.interpolation_type = "SMOOTHSTEP"
    tree.links.new(value, contrast.inputs["Value"])
    contrast.inputs["From Min"].default_value, contrast.inputs["From Max"].default_value = source
    contrast.inputs["To Min"].default_value, contrast.inputs["To Max"].default_value = target
    return contrast.outputs["Result"]


def _surface_wash_contrast(tree, role):
    distance = tree.nodes.new("ShaderNodeCameraData").outputs["View Distance"]
    contrast = _smooth_range(tree, distance, (2.5, 6), (.24, 1))
    if role == "Floors":
        # The camera axis keeps the adjustment uniform across the floor. Fade it
        # in as the camera tilts down toward the overhead shots.
        axis = tree.nodes.new("ShaderNodeVectorTransform")
        axis.vector_type, axis.convert_from, axis.convert_to = "VECTOR", "CAMERA", "WORLD"
        axis.inputs["Vector"].default_value = (0, 0, -1)
        tilt = _vector(tree, "DOT_PRODUCT", axis.outputs["Vector"], (0, 0, 1))
        overhead_limit = _smooth_range(tree, tilt, (.50, .64), (1, .46))
        contrast = _math(tree, "MINIMUM", contrast, overhead_limit)
    return contrast


def _paper_and_density(tree, aspect, paper_colors, color, strength, *, role=None):
    # Window coordinates keep fibers and wash fields on the sheet when the camera moves.
    window = tree.nodes.new("ShaderNodeTexCoord").outputs["Window"]
    coordinates = _vector(tree, "MULTIPLY", window, (aspect, 1, 1))
    paper = _mix(tree, _noise(tree, coordinates, 720, 1),
                 color(paper_colors["shade"]), color(paper_colors["light"]))
    brush = _vector(tree, "MULTIPLY", coordinates, (1, 2.8, 1))
    broad = _math(tree, "MULTIPLY", _noise(tree, brush, 15, 2.4), .82)
    granulation = _math(tree, "MULTIPLY", _noise(tree, coordinates, 115, 2), .18)
    field = _math(tree, "ADD", broad, granulation)
    if role is not None:
        # Broad mottling is much more visible on a close wall. Keep the mean pigment.
        variation = _math(tree, "MULTIPLY", _math(tree, "SUBTRACT", field, .5), _surface_wash_contrast(tree, role))
        field = _math(tree, "ADD", .5, variation)
    density = _math(tree, "ADD", strength * .35, _math(tree, "MULTIPLY", field, strength * 1.3))
    return paper, density


def _wall_wash(tree, pigment, cool, density):
    normal = tree.nodes.new("ShaderNodeNewGeometry").outputs["Normal"]
    face = _vector(tree, "DOT_PRODUCT", normal, (.45, -.15, -.5))
    pigment = _mix(tree, _math(tree, "ADD", .42, face), pigment, cool)
    upward = _vector(tree, "DOT_PRODUCT", normal, (0, 0, 1))
    # Leave the cut tops nearly white, as unpainted section edges on the drawing.
    cap = _math(tree, "SUBTRACT", 1, _math(tree, "MULTIPLY", upward, .65))
    return pigment, _math(tree, "MULTIPLY", density, cap)


def _board_joints(tree, pigment, joint_color, floor_angle):
    rotate = tree.nodes.new("ShaderNodeVectorRotate")
    rotate.inputs["Axis"].default_value = (0, 0, 1)
    rotate.inputs["Angle"].default_value = -floor_angle
    tree.links.new(tree.nodes.new("ShaderNodeNewGeometry").outputs["Position"], rotate.inputs["Vector"])
    axes = tree.nodes.new("ShaderNodeSeparateXYZ")
    tree.links.new(rotate.outputs["Vector"], axes.inputs[0])
    rows = _math(tree, "FRACT", _math(tree, "DIVIDE", axes.outputs["Y"], .16), 0)
    joints = _math(tree, "LESS_THAN", rows, .023)
    return _mix(tree, _math(tree, "MULTIPLY", joints, .15), pigment, joint_color)


def _contact_wash(tree, base, radius, strength, tint):
    contact = tree.nodes.new("ShaderNodeAmbientOcclusion")
    contact.samples = 24
    contact.inputs["Distance"].default_value = radius
    occlusion = _math(tree, "SUBTRACT", 1, contact.outputs["AO"])
    return _mix(tree, _math(tree, "MULTIPLY", occlusion, strength), base, tint)


def _emission(tree, fill):
    wash = tree.nodes.new("ShaderNodeEmission")
    _input(tree, fill, wash.inputs["Color"])
    tree.links.new(wash.outputs[0], tree.nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])


def _paint(material, palette, role, color, aspect, floor_angle):
    fill, ink, strength = palette["paints"][role]
    material.diffuse_color = color(fill)
    material.line_color = color(ink)
    tree = material.node_tree
    tree.nodes.clear()
    paper, density = _paper_and_density(tree, aspect, palette["paper"], color, strength, role=role)
    pigment = material.diffuse_color[:]
    if role == "Walls":
        pigment, density = _wall_wash(tree, pigment, color(palette["cool_wall"]), density)
    if role == "Floors":
        pigment = _board_joints(tree, pigment, color(palette["floor_joint"]), floor_angle)
    fill = _mix(tree, density, paper, pigment)
    # Let the floor carry a slightly wider wash around walls and furniture feet.
    radius, strength = (.26, .33) if role == "Floors" else (.16, .19)
    _emission(tree, _contact_wash(tree, fill, radius, strength, color(palette["contact_ink"])))


def _painted_paper(tree, aspect, palette, color):
    paper, density = _paper_and_density(tree, aspect, palette["paper"], color, .07)
    return _mix(tree, density, paper, color(palette["paper"]["wash"]))


def _display_surface(scene, center, span, aspect, palette, color):
    # Place the sheet below the measured floor, wide enough for the overview.
    # It shares the world's paper wash, so its edge blends into the background.
    bpy.ops.mesh.primitive_plane_add(size=max(120, span * 32), location=(center.x, center.y, -.032))
    sheet = bpy.context.object
    sheet.name = "Colored Linework / Paper"
    sheet["floor_plan_render_underlay"] = True
    sheets = bpy.data.collections.new("Colored Linework / Paper")
    scene.collection.children.link(sheets)
    for collection in list(sheet.users_collection):
        collection.objects.unlink(sheet)
    sheets.objects.link(sheet)
    material = bpy.data.materials.new("Colored Linework / Paper")
    sheet.data.materials.append(material)
    if bpy.app.version < (5, 0, 0):
        material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    paper = _painted_paper(tree, aspect, palette, color)
    _emission(tree, _contact_wash(tree, paper, .44, .29, color(palette["paper_contact_ink"])))
    return sheets


def apply(scene, materials, palette, linear_color, floor_angle, center, span):
    """Use the approved wash treatment on the scene's existing geometry and cameras."""
    def color(hexcode):
        return (*linear_color(hexcode), 1)

    aspect = scene.render.resolution_x / scene.render.resolution_y
    openings = materials["oak"].copy()
    openings.name = "Colored Linework / Aperture wash"
    for role, material in {**materials, "Openings": openings}.items():
        _paint(material, palette, role, color, aspect, floor_angle)

    sheets = _display_surface(scene, center, span, aspect, palette, color)
    if bpy.app.version < (5, 0, 0):
        scene.world.use_nodes = True
    world = scene.world.node_tree
    world.nodes.clear()
    background = world.nodes.new("ShaderNodeBackground")
    world.links.new(_painted_paper(world, aspect, palette, color), background.inputs["Color"])
    world.links.new(background.outputs[0], world.nodes.new("ShaderNodeOutputWorld").inputs["Surface"])

    scene.cycles.use_denoising = False
    scene.cycles.use_animated_seed = False
    scene.cycles.max_bounces = 0
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0
    scene.render.use_freestyle = True
    layer = bpy.context.view_layer
    layer.use_freestyle = True
    sets = layer.freestyle_settings.linesets
    outlines = sets.active or sets.new("Drawn outlines")
    outlines.select_silhouette = outlines.select_border = outlines.select_crease = True
    # A low camera can see the far edge of the sheet. Keep that edge out of the ink.
    outlines.select_by_collection = True
    outlines.collection = sheets
    outlines.collection_negation = "EXCLUSIVE"
    pen = outlines.linestyle
    # Scale the 2.05 px stroke in the approved 1080 px render.
    pen.thickness = max(1, 2.05 * scene.render.resolution_y / 1080)
    pen.alpha = .64
    ink = pen.color_modifiers.new("Ink by material", "MATERIAL")
    ink.material_attribute = "LINE"
    ink.use_ramp = False
    return openings
