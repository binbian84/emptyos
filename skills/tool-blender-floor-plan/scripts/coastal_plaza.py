"""Editable seafront plaza geometry and its render materials."""

import math
import random

import bpy

PLINTH_BOTTOM = -.64

# Each entry is the miniature color, the watercolor pigment, and the ink.
PALETTE = {
    "Base": ("AAA18B", "B7A98E", "857B6A"),
    "Pavers": ("DCD4BA", "DED0AF", "AAA28B"),
    "Promenade": ("C6C7BD", "C8C9BB", "9A9C8F"),
    "Grout": ("B2B4AB", "BABAB0", "AAA99C"),
    "Road edge": ("EEE4CB", "E6DBC4", "B2A891"),
    "Sand": ("E6CA8D", "EACE96", "CDBB91"),
    "Wet sand": ("D7C59E", "DAC59E", "B9AA87"),
    "Sea": ("4B969F", "45929E", "5E949D"),
    "Shallows": ("74B0B0", "70AEAE", "77A9A4"),
    "Foam": ("D8ECE3", "CFE5DA", "B7D4CC"),
    "Ripples": ("87BDC0", "78B5B8", "78AEAE"),
    "Planting": ("ADB488", "A9B28A", "8C9879"),
    "Soil": ("817768", "877969", "796F62"),
    "Bark": ("8A7559", "92795E", "726757"),
    "Needles": ("678167", "608267", "526D59"),
    "New needles": ("7C9870", "72956D", "617D5F"),
    "Seat timber": ("B8895D", "BB926E", "907659"),
    "Steel": ("6C7770", "717C75", "5C6B63"),
}


def materials_for(coastal, ink, palette, scene, *, blockout):
    result = {}
    for name, (coastal_hex, pigment_hex, ink_hex) in PALETTE.items():
        noisy = name in {"Pavers", "Promenade", "Sand", "Wet sand", "Soil", "Planting"}
        glossy = name in {"Sea", "Shallows"}
        hue = ("8DA2A3" if glossy else "BEB8A9") if blockout else coastal_hex
        material = coastal.material(f"Plaza / {name}", hue, .30 if glossy else .79,
                                    scale=16 if noisy and not blockout else 0, shade=.86, bump=.0008)
        if ink:
            def rgba(hexcode):
                return (*coastal.linear_color(hexcode), 1)

            pigment = rgba(pigment_hex)
            material.diffuse_color = pigment
            material.line_color = rgba(ink_hex)
            tree = material.node_tree
            tree.nodes.clear()
            if name in {"Needles", "New needles", "Bark", "Base", "Steel"}:
                normal = tree.nodes.new("ShaderNodeNewGeometry").outputs["Normal"]
                shade = ink["_vector"](tree, "DOT_PRODUCT", normal, (-.26, -.13, .48))
                pigment = ink["_mix"](tree, ink["_math"](tree, "ADD", .47, shade),
                                      tuple(value * .70 for value in pigment[:3]) + (1,), pigment)
            if noisy:
                aspect = scene.render.resolution_x / scene.render.resolution_y
                paper, density = ink["_paper_and_density"](tree, aspect, palette["paper"], rgba, .12, role="Floors")
                pigment = ink["_mix"](tree, density, pigment, paper)
            if name not in {"Foam", "Ripples", "Sea", "Shallows", "Wet sand", "Grout"}:
                pigment = ink["_contact_wash"](tree, pigment, .48, .29, rgba("756E67"))
            ink["_emission"](tree, pigment)
        result[name] = material
    return result


class Model:
    def __init__(self, collection, materials):
        self.collection = collection
        self.materials = materials

    def mesh(self, name, vertices, faces, material):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        self.collection.objects.link(obj)
        mesh.materials.append(self.materials[material])
        return obj

    def face(self, name, points, height, material):
        return self.mesh(name, [(x, y, height) for x, y in points], [tuple(range(len(points)))], material)

    def strip(self, name, lower, upper, height, material):
        size = len(lower)
        vertices = [(x, y, height) for x, y in [*lower, *upper]]
        faces = [(i, i + 1, size + i + 1, size + i) for i in range(size - 1)]
        return self.mesh(name, vertices, faces, material)

    def solid(self, name, points, bottom, top, material):
        size = len(points)
        vertices = [(x, y, height) for height in (bottom, top) for x, y in points]
        faces = [tuple(reversed(range(size))), tuple(range(size, size * 2))]
        faces += [(i, (i + 1) % size, (i + 1) % size + size, i + size) for i in range(size)]
        return self.mesh(name, vertices, faces, material)


def raised_band(model, name, lower, upper, top, material):
    model.strip(name, lower, upper, top, material)
    for end, edge in enumerate((lower, upper)):
        vertices = [(x, y, z) for z in (-.33, top) for x, y in edge]
        n = len(edge)
        faces = [(i, i+n, i+n+1, i+1) for i in range(n - 1)]
        if not end:
            faces = [tuple(reversed(face)) for face in faces]
        model.mesh(name + f" / lip {end+1}", vertices, faces, material)
    for end in (0, -1):
        model.mesh(name + (" / west edge" if end == 0 else " / east edge"),
                   [(x, y, z) for z in (-.33, top) for x, y in (lower[end], upper[end])],
                   [(0, 1, 3, 2) if end else (1, 0, 2, 3)], material)


def offset(edge, amount):
    return [(x, y + amount) for x, y in edge]


def rounded_rectangle(cx, cy, width, depth, corner):
    corner = min(corner, width * .49, depth * .49)
    points = []
    for sx, sy, start in ((1, 1, 0), (-1, 1, 90), (-1, -1, 180), (1, -1, 270)):
        x = cx + sx * (width / 2 - corner)
        y = cy + sy * (depth / 2 - corner)
        for step in range(5):
            theta = math.radians(start + step * 22.5)
            points.append((x + corner * math.cos(theta), y + corner * math.sin(theta)))
    return points


def shoreline(model, shoreline, paving, width, depth, walk_width):
    bottom = [(x, 0) for x, _ in shoreline]
    rear = [(x, depth) for x, _ in shoreline]
    walk_back = offset(paving, walk_width)
    raised_band(model, "Sea", bottom, offset(shoreline, -.42), -.15, "Sea")
    raised_band(model, "Shallow water", offset(shoreline, -.42), shoreline, -.145, "Shallows")
    raised_band(model, "Wet sand", shoreline, offset(shoreline, .29), -.12, "Wet sand")
    raised_band(model, "Beach", offset(shoreline, .29), paving, -.086, "Sand")
    raised_band(model, "Seafront promenade", paving, walk_back, .009, "Promenade")
    raised_band(model, "Seating plaza", walk_back, rear, .014, "Pavers")
    model.strip("Surf at shoreline", offset(shoreline, -.09), offset(shoreline, -.024), -.141, "Foam")
    model.strip("Seaward kerb", offset(paving, .035), offset(paving, .15), .024, "Road edge")
    model.strip("Inlaid promenade line", offset(paving, .39), offset(paving, .43), .012, "Road edge")
    model.strip("Plaza paving band", offset(walk_back, -.15), offset(walk_back, -.061), .012, "Road edge")

    waves = random.Random(42)
    rows = min(5, max(1, math.floor((min(y for _, y in shoreline) - .65) / .49)))
    columns = math.floor((width - 1.05) / 1.57) + 1
    for row in range(rows):
        for column in range(columns):
            x = .48 + column * 1.57 + waves.uniform(0, .34)
            y = .46 + row * .49 + waves.uniform(-.085, .14)
            length = min(waves.uniform(.16, .54), width - x)
            model.face(f"Wave dash {row+1}.{column+1}",
                       [(x, y), (x + length, y + .005), (x + length * .8, y + .043), (x + .035, y + .047)],
                       -.143, "Foam" if (row + column) % 6 == 0 else "Ripples")

    edges = tuple(zip(paving, paving[1:]))

    def paving_y(x):
        a, b = next((a, b) for a, b in edges if x <= b[0])
        return a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0])

    for index in range(1, math.ceil(width / .93)):
        x = index * .93
        if x >= width:
            break
        right = min(x + .028, width)
        edge = paving_y(x)
        levels = [edge, paving_y(right), *(y for station, y in paving if x < station < right)]
        start_y = max(edge + .44, max(levels))
        end_y = min(edge + walk_width - .15, min(levels) + walk_width)
        if start_y < end_y:
            model.face(f"Promenade expansion joint {index}", [(x, start_y), (right, start_y),
                       (right, end_y), (x, end_y)], .011, "Grout")


def tree(model, coastal, details, index):
    x, y = details["center"]
    size, height = details["size"], details["height"]
    pit = rounded_rectangle(x, y, size, size * .91, .22)
    model.solid(f"Tree pit {index} / limestone", pit, .012, .23, "Road edge")
    soil = rounded_rectangle(x, y, size * .82, size * .74, .19)
    model.face(f"Tree pit {index} / soil", soil, .233, "Soil")
    root = bpy.data.objects.new(f"Coastal pine {index}", None)
    model.collection.objects.link(root)
    root.location = (x, y, 0)
    coastal.part(root, model.collection, "Trunk", (0, 0, height * .24), (.16, .17, height * .46),
                 model.materials["Bark"], .024, oval=True)
    rng = random.Random(37 + index)
    for layer, (center, radius, crown_height) in enumerate((
        (.36, .25, .31), (.48, .215, .30), (.60, .178, .27), (.72, .135, .22), (.82, .087, .18),
    )):
        z = height * center
        sides = 14
        ring = []
        for k in range(sides):
            angle = (k + (layer % 2) * .44) * math.tau / sides
            reach = height * radius * rng.uniform(.87, 1.06)
            ring.append((reach * math.cos(angle), reach * math.sin(angle), z + rng.uniform(-.075, .075)))
        upper = [(vx * .51, vy * .51, vz + height * crown_height * .43) for vx, vy, vz in ring]
        vertices = [*ring, *upper, (.025 * layer, -.016 * min(index, 5), z + height * crown_height)]
        faces = [tuple(reversed(range(sides)))]
        for k in range(sides):
            nxt = (k + 1) % sides
            faces.extend(((k, nxt, sides + nxt, sides + k), (sides + k, sides + nxt, sides * 2)))
        crown = model.mesh(f"{root.name} / bough {layer+1}", vertices, faces,
                           "New needles" if layer in {2, 4} else "Needles")
        crown.parent = root
        for polygon in crown.data.polygons:
            polygon.use_smooth = True
    return root


def bench(model, coastal, details, index):
    root = bpy.data.objects.new(f"Promenade bench {index}", None)
    model.collection.objects.link(root)
    root.location = (*details["center"], .018)
    root.rotation_euler.z = math.radians(details["angle"])

    def part(label, position, size, material):
        coastal.part(root, model.collection, label, position, size, model.materials[material], .024)

    for x in (-.72, .72):
        part("Support", (x, .00, .25), (.105, .40, .50), "Steel")
        part("Back upright", (x, .235, .58), (.063, .066, .61), "Steel")
    for y in (-.154, -.052, .05, .152):
        part("Seat slat", (0, y, .49), (1.78, .087, .062), "Seat timber")
    for z in (.65, .771, .892):
        part("Back slat", (0, .216, z), (1.78, .061, .102), "Seat timber")
    return root


def build(scene, footprint, spec, coastal, ink, palette, animate_drop, *, blockout=False):
    coll = bpy.data.collections.new("Seafront plaza")
    scene.collection.children.link(coll)
    model = Model(coll, materials_for(coastal, ink, palette, scene, blockout=blockout))
    model.solid("Miniature plinth", footprint, PLINTH_BOTTOM, -.33, "Base")
    width, depth = (max(p[i] for p in footprint) for i in (0, 1))
    shoreline(model, spec["shore"], spec["paving_edge"], width, depth, spec["walk_width"])

    for i, garden in enumerate(spec.get("gardens", []), 1):
        cx, cy = garden["center"]
        w, d = garden["size"]
        island = rounded_rectangle(cx, cy, w, d, min(.52, w / 2, d / 2) * .99)
        model.solid(f"Dune garden {i}", island, .013, .081, "Planting")
        rng = random.Random(80 + i)
        # The outer clumps sit 11.5% in from each end. Keep leaf tips within the edited garden.
        leaf_scale = min(1, w * .115 / .21, d * .30 / .21)
        for clump in range(9):
            x = cx + w * (.77 * clump / 8 - .385)
            y = cy + d * rng.uniform(-.2, .18)
            points, faces = [], []
            for leaf in range(4):
                angle = rng.uniform(0, math.tau)
                dx, dy = math.cos(angle), math.sin(angle)
                start = len(points)
                spread = rng.uniform(.09, .21) * leaf_scale
                points.extend(((x-dy*.04*leaf_scale, y+dx*.04*leaf_scale, .084),
                               (x+dy*.043*leaf_scale, y-dx*.043*leaf_scale, .084),
                               (x+dx*spread, y+dy*spread, rng.uniform(.18, .33))))
                faces.append((start, start+1, start+2))
            model.mesh(f"Dune garden {i} / grasses {clump+1}", points, faces, "Needles")
    for index, details in enumerate(spec["tree_pits"], 1):
        animate_drop(tree(model, coastal, details, index), 13, 33)
    for index, details in enumerate(spec["benches"], 1):
        animate_drop(bench(model, coastal, details, index), 24, 43)
