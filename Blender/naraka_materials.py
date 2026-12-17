"""Build Blender preview materials and static cards for verified Worker model imports.

The FBX remains authoritative for vertex order, skinning and triangle winding. Only
the vertices of validated, collapsed cards are moved. Existing Blender exports,
the user's external files, and unrelated objects are left alone.
"""
from collections import Counter, defaultdict
from math import isfinite
from pathlib import Path
import re

import bpy
from mathutils import Vector


def _plain(name):
    return re.sub(r"\.\d{3,}$", "", name).casefold()


def _mesh_name(entry):
    return (entry.get("Path") or "").replace("\\", "/").split("/")[-1].casefold()


def _unique(items, key):
    # A name collision between different renderers is not a valid binding.
    groups = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    return {k: v[0] for k, v in groups.items() if k and len(v) == 1}


def _points(data, key, count, width):
    points = data.get(key) or []
    if len(points) != count or any(len(v) != width or not all(map(isfinite, v)) for v in points):
        raise ValueError(f"{key} 数量或数值不符")
    return points


def _card_plan(mesh, data):
    """Validate the entire batch before moving a single corner."""
    n = len(mesh.vertices)
    if not n or n % 4 or n != data.get("VertexCount") or len(mesh.polygons) != n // 2:
        raise ValueError("饰片顶点或三角面数量不符")
    if mesh.shape_keys:
        raise ValueError("饰片带形态键")
    uv0 = _points(data, "UV0", n, 2)
    offsets = _points(data, "UV1", n, 2)
    uv2 = _points(data, "UV2", n, 2) if data.get("UV2") else None
    positions = _points(data, "Positions", n, 3)
    tris = _points(data, "Triangles", n // 2, 3)
    actual = Counter(tuple(sorted(p.vertices)) for p in mesh.polygons)
    if Counter(tuple(sorted(t)) for t in tris) != actual:
        raise ValueError("三角面索引不符")
    if not mesh.uv_layers:
        raise ValueError("导入网格没有 UV0")
    uv = mesh.uv_layers[0].data
    for loop in mesh.loops:
        v = uv[loop.index].uv
        a, b = uv0[loop.vertex_index]
        if abs(v.x - a) > 1e-5 or abs(v.y - b) > 1e-5:
            raise ValueError("UV0 与源顶点顺序不符")

    # The native Blender importer reflects Unity X in these local-space meshes.
    # Refuse foreign axes/units or already-expanded geometry instead of guessing.
    for vert, (x, y, z) in zip(mesh.vertices, positions):
        if (vert.co - Vector((-x, y, z))).length > 1e-5:
            raise ValueError("饰片已展开或顶点位置不符")
    neighbors = [set() for _ in range(n)]
    for poly in mesh.polygons:
        for k in poly.vertices:
            neighbors[k].update(poly.vertices)
    visited = set()
    for k in range(n):
        if k in visited:
            continue
        group = set().union(*(neighbors[i] for i in neighbors[k]))
        if len(group) != 4 or group & visited or any(not neighbors[i] <= group for i in group):
            raise ValueError("饰片没有独立四角")
        if any((mesh.vertices[i].co - mesh.vertices[k].co).length > 1e-6 for i in group):
            raise ValueError("存在已展开的四角")
        if len({tuple(offsets[i]) for i in group}) != 4 or any(
                abs(sum(offsets[i][axis] for i in group)) > 1e-5 for axis in (0, 1)):
            raise ValueError("饰片角点偏移不对称")
        visited.update(group)
    if any(max(abs(x), abs(z)) > .5 for x, z in offsets):
        raise ValueError("饰片角点超出角色模型单位范围")
    positions = [v.co + Vector((x, 0, z)) for v, (x, z) in zip(mesh.vertices, offsets)]
    for poly in mesh.polygons:
        a, b, c = (positions[i] for i in poly.vertices)
        if (b - a).cross(c - a).length_squared < 1e-22:
            raise ValueError("展开后仍有零面积三角面")
    channels = {"UV1": offsets}
    if uv2:
        channels["UV2"] = uv2
    if len(mesh.uv_layers) + sum(k not in mesh.uv_layers for k in channels) > 8:
        raise ValueError("没有空余 UV 层")
    return positions, channels


def _expand(ob, data):
    mesh = ob.data
    positions, channels = _card_plan(mesh, data)
    for name, values in channels.items():
        layer = mesh.uv_layers.get(name) or mesh.uv_layers.new(name=name, do_init=False)
        for loop in mesh.loops:
            layer.data[loop.index].uv = values[loop.vertex_index]
    mesh.uv_layers.active_index = 0
    mesh.uv_layers[0].active_render = True
    for vertex, p in zip(mesh.vertices, positions):
        vertex.co = p
    mesh.update()
    mesh.normals_split_custom_set_from_vertices([(0, -1, 0)] * len(positions))
    ob["naraka_billboards"] = len(positions) // 4
    return len(positions) // 4


def _node(tree, kind, x, y, label=""):
    node = tree.nodes.new(kind)
    node.location = x, y
    node.label = label
    return node


def _bc5_group():
    group = bpy.data.node_groups.new("BC5 · 重建正向法线 Z", "ShaderNodeTree")
    group.interface.new_socket(name="RG", in_out="INPUT", socket_type="NodeSocketColor")
    group.interface.new_socket(name="XYZ", in_out="OUTPUT", socket_type="NodeSocketColor")
    link = group.links.new
    src = _node(group, "NodeGroupInput", -900, 0)
    dst = _node(group, "NodeGroupOutput", 750, 0)
    # Encode z = sqrt(max(0, 1 - dot(rg*2-1, rg*2-1))) in [0, 1].
    xy = _node(group, "ShaderNodeVectorMath", -690, -110)
    xy.operation = "MULTIPLY_ADD"
    xy.inputs[1].default_value = (2, 2, 0)
    xy.inputs[2].default_value = (-1, -1, 0)
    link(src.outputs[0], xy.inputs[0])
    dot = _node(group, "ShaderNodeVectorMath", -465, -110)
    dot.operation = "DOT_PRODUCT"
    link(xy.outputs[0], dot.inputs[0])
    link(xy.outputs[0], dot.inputs[1])
    rem = _node(group, "ShaderNodeMath", -260, -110)
    rem.operation = "SUBTRACT"
    rem.inputs[0].default_value = 1
    rem.use_clamp = True
    link(dot.outputs[1], rem.inputs[1])
    sq = _node(group, "ShaderNodeMath", -50, -110)
    sq.operation = "SQRT"
    link(rem.outputs[0], sq.inputs[0])
    enc = _node(group, "ShaderNodeMath", 160, -110)
    enc.operation = "MULTIPLY_ADD"
    enc.inputs[1].default_value = .5
    enc.inputs[2].default_value = .5
    link(sq.outputs[0], enc.inputs[0])
    sep = _node(group, "ShaderNodeSeparateXYZ", -260, 190)
    link(src.outputs[0], sep.inputs[0])
    join = _node(group, "ShaderNodeCombineXYZ", 470, 0)
    link(sep.outputs[0], join.inputs[0])
    link(sep.outputs[1], join.inputs[1])
    link(enc.outputs[0], join.inputs[2])
    link(join.outputs[0], dst.inputs[0])
    return group


def _bc5(image, encoding):
    if encoding:
        return str(encoding).upper() == "BC5"
    # Legacy manifests have no UnityFormat. Only infer two-channel normals when
    # sampled B is consistently zero and the other two channels carry data.
    pixels = image.pixels
    count = len(pixels) // 4
    if not count:
        return False
    samples = [pixels[(i * count // 29)*4:(i * count // 29)*4+3] for i in range(29)]
    return all(b < .002 for r, g, b in samples) and any(r > .2 and g > .2 for r, g, b in samples)


def _tex_slots(fbx, unity, files):
    result = {}
    normal_rg = {}
    # FbxMaterials retains exported filenames on older manifests and for
    # shared skin colours resolved by the Worker.
    for slot in (fbx.get("Slots") or []) + (unity.get("TextureSlots") or []):
        filename = slot.get("File")
        if not filename:
            continue
        info = files.get(filename, {})
        # Packed NX includes additional pattern, armour and edge textures. Only the
        # renderer's explicit primary normal sampler supplies the tangent XY pair.
        if (filename.casefold().endswith("_nx.png") and
                slot.get("Slot") in {"_NormalTexture", "_NormalBentMap"}):
            normal_rg[filename] = slot
        role = slot.get("Role") or info.get("Role")
        if role not in {"BaseColor", "Normal", "MRAV", "Emission"}:
            stem = filename.casefold().removesuffix(".png")
            if slot.get("Dest") == 0:
                role = "BaseColor"
            elif slot.get("Dest") == 3 and not stem.endswith("_nx"):
                role = "Normal"
            elif stem.endswith("_mrav"):
                role = "MRAV"
            elif stem.endswith("_em"):
                role = "Emission"
            else:
                continue
        if role == "MRAV" and not filename.casefold().endswith("_mrav.png"):
            continue
        if role == "Normal" and filename.casefold().endswith("_nx.png"):
            continue
        result[role] = (slot, slot.get("UnityFormat") or info.get("UnityFormat"))
    if "Normal" not in result and len(normal_rg) == 1:
        result["Normal"] = (next(iter(normal_rg.values())), "NX_RG")
    return result


def _load_image(folder, slot, color, images):
    name = slot["File"]
    if not name.casefold().endswith(".png") or any(c in name for c in "/\\:\0"):
        raise ValueError(f"贴图文件名无效 {name}")
    path = folder / name
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"缺少本地贴图 {name}")
    key = (path, color)
    if key not in images:
        # Do not change colour-space settings of an image from another scene.
        im = bpy.data.images.load(str(path), check_existing=False)
        if not im.size[0]:
            raise ValueError(f"贴图无法解码 {name}")
        if not color:
            im.colorspace_settings.name = "Non-Color"
            im.alpha_mode = "CHANNEL_PACKED"
        images[key] = im
    return images[key]


def _texture(tree, image, slot, label, x, y, uv_layer=""):
    tex = _node(tree, "ShaderNodeTexImage", x, y, label)
    tex.image = image
    scale = slot.get("Scale") or {}
    offset = slot.get("Offset") or {}
    s = (scale.get("X", 1), scale.get("Y", 1), 1)
    d = (offset.get("X", 0), offset.get("Y", 0), 0)
    if uv_layer or s != (1, 1, 1) or d != (0, 0, 0):
        uv = _node(tree, "ShaderNodeUVMap", x - 480, y)
        uv.uv_map = uv_layer
        vector = uv.outputs[0]
        if s != (1, 1, 1) or d != (0, 0, 0):
            transform = _node(tree, "ShaderNodeVectorMath", x - 220, y)
            transform.operation = "MULTIPLY_ADD"
            transform.inputs[1].default_value = s
            transform.inputs[2].default_value = d
            tree.links.new(vector, transform.inputs[0])
            vector = transform.outputs[0]
        tree.links.new(vector, tex.inputs["Vector"])
    return tex

def _material(name, textures, unity, card, ctx):
    folder, images, report = ctx["folder"], ctx["images"], ctx["report"]
    maps = {}
    for role, (slot, fmt) in textures.items():
        try:
            image = _load_image(folder, slot, role == "BaseColor", images)
        except (ValueError, RuntimeError, OSError) as error:
            report["warnings"].append(f"{name} · {error}")
            continue
        maps[role] = (image, slot, fmt)
    if "BaseColor" not in maps:
        return None
    mat = bpy.data.materials.new(name + " · 还原")
    mat.use_nodes = True
    mat["naraka_source_material"] = name
    tree = mat.node_tree
    link = tree.links.new
    p = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
    p.location = 90, 390
    next(n for n in tree.nodes if n.type == "OUTPUT_MATERIAL").location = 465, 390
    image, slot, _ = maps["BaseColor"]
    base = _texture(tree, image, slot, "主色", -1200, 635)
    base.name = "NR_BaseColor"
    link(base.outputs["Color"], p.inputs["Base Color"])
    key = name.casefold()
    sheer = "_cb_" in key or "_cf_" in key or unity.get("Mode") in (2, 3)
    is_skin = key in ("female_body", "male_body") or "_skin_" in key
    is_s1 = key.startswith("ch_f_ming_fengzhao_") and "_lv_s1" in key
    p.inputs["Roughness"].default_value = .46 if is_skin else .38
    p.inputs["Specular IOR Level"].default_value = .33

    # The alpha channel is often data rather than opacity. Clip confirmed
    # cutouts and preserve continuous alpha on translucent/strand materials.
    if card or sheer or any(k in key for k in ("_hair", "_lash", "eyelash")):
        link(base.outputs["Alpha"], p.inputs["Alpha"])
        mat["naraka_alpha"] = "blend"
    elif unity.get("Mode") == 1 or (is_s1 and "body02_" in key):
        cut = _node(tree, "ShaderNodeMath", -530, 575, "饰边裁切")
        cut.operation = "GREATER_THAN"
        cutoff = unity.get("Cutoff")
        cut.inputs[1].default_value = cutoff if isinstance(cutoff, (float, int)) and 0 < cutoff < 1 else .5
        link(base.outputs["Alpha"], cut.inputs[0])
        link(cut.outputs[0], p.inputs["Alpha"])
        mat["naraka_alpha"] = "clip"
    else:
        mat["naraka_alpha"] = "opaque"

    if "Normal" in maps:
        image, slot, fmt = maps["Normal"]
        normal = _texture(tree, image, slot, "法线", -1200, -95)
        normal.name = "NR_Normal"
        color = normal.outputs["Color"]
        if fmt == "NX_RG" or _bc5(image, fmt):
            if "bc5" not in ctx:
                ctx["bc5"] = _bc5_group()
            decode = _node(tree, "ShaderNodeGroup", -770, -100, "BC5 · RG → XYZ")
            decode.node_tree = ctx["bc5"]
            decode.width = 200
            link(color, decode.inputs[0])
            color = decode.outputs[0]
            if fmt == "NX_RG":
                mat["naraka_nx_rg"] = True
                decode.label = "NX · RG → XYZ"
                report["nx_rg"] = report.get("nx_rg",0) + 1
            else:
                mat["naraka_bc5"] = True
                report["bc5"] += 1
        normal_map = _node(tree, "ShaderNodeNormalMap", -325, -100)
        normal_map.inputs["Strength"].default_value = .38 if fmt=="NX_RG" else .45 if card else .55 if sheer else .65
        link(color, normal_map.inputs["Color"])
        link(normal_map.outputs[0], p.inputs["Normal"])

    if "MRAV" in maps:
        image, slot, _ = maps["MRAV"]
        mrav = _texture(tree, image, slot, "MRAV · 非颜色数据", -1200, 265)
        mrav.name = "NR_MRAV"
        sep = _node(tree, "ShaderNodeSeparateColor", -810, 265)
        link(mrav.outputs["Color"], sep.inputs[0])
        # Calibrated preview ranges. Leave A available for the game shader.
        rough = _node(tree, "ShaderNodeMath", -555, 170, "衣料粗糙度")
        rough.operation = "MULTIPLY_ADD"
        rough.inputs[1].default_value = .27 if sheer else .29
        rough.inputs[2].default_value = .22 if sheer else .14
        link(sep.outputs[1], rough.inputs[0])
        link(rough.outputs[0], p.inputs["Roughness"])
        metal = _node(tree, "ShaderNodeMath", -315, 235, "金属反光")
        metal.operation = "MULTIPLY"
        metal.inputs[1].default_value = .12 if sheer else .32
        link(sep.outputs[0], metal.inputs[0])
        link(metal.outputs[0], p.inputs["Metallic"])
        shade = _node(tree, "ShaderNodeMixRGB", -320, 545, "微量遮蔽")
        shade.blend_type = "MULTIPLY"
        shade.inputs[0].default_value = .22
        link(base.outputs[0], shade.inputs[1])
        link(sep.outputs[2], shade.inputs[2])
        link(shade.outputs[0], p.inputs["Base Color"])
        p.inputs["Anisotropic"].default_value = .13 if sheer else .3
        report["mrav"] += 1

    if "Emission" in maps and (card == 2 or (is_s1 and "body04_" in key)):
        image, slot, _ = maps["Emission"]
        glow = _texture(tree, image, slot, "发光遮罩", -1200, -490, "UV2" if card else "")
        power = _node(tree, "ShaderNodeMath", -555, -500, "静态珠光")
        power.operation = "MULTIPLY"
        power.inputs[1].default_value = .38 if card else .95
        link(glow.outputs["Alpha"], power.inputs[0])
        link(power.outputs[0], p.inputs["Emission Strength"])
        if card:
            p.inputs["Emission Color"].default_value = (1, .72, .285, 1)
        else:
            link(base.outputs[0], p.inputs["Emission Color"])
    report["materials"] += 1
    return mat


def _hidden(ob, kind, report):
    ob["naraka_" + kind] = True
    ob.hide_set(True)
    ob.hide_render = True
    report[kind + "_hidden"] += 1


def prepare(objects, manifest, metadata):
    """Apply only to freshly imported, already hash-checked Worker models."""
    report = dict(materials=0, bc5=0, mrav=0, billboards=0, fx_hidden=0, lod_hidden=0, warnings=[])
    if metadata.get("Schema") != "NarakaAssetDesk.Model/1":
        return report
    meshes = [ob for ob in objects if ob.type == "MESH" and not ob.get("naraka_prepared")]
    if not meshes:
        return report
    rows = _unique((metadata.get("Geometry") or {}).get("Meshes") or [], _mesh_name)
    fbx = _unique(metadata.get("FbxMaterials") or [], lambda x: (x.get("Name") or "").casefold())
    unity = _unique((metadata.get("UnityDependencies") or {}).get("Materials") or [],
                    lambda x: (x.get("Name") or "").casefold())
    files = _unique(metadata.get("FbxTextureFiles") or [], lambda x: x.get("File"))
    source = (metadata.get("Source") or {}).get("Name") or ""
    lod = (metadata.get("LodSelection") or {}).get("Mode")
    # Compatibility only for the two verified S1 skirt alternatives in older exports.
    legacy = source.casefold().removesuffix(".fbx").removesuffix("_ui") == "ch_f_ming_fengzhao_lv_s1_billboard"
    ctx = {"folder": Path(manifest).resolve().parent, "images": {}, "report": report}
    materials = {}
    fx_collection = None
    has_body = any(not _plain(ob.name).startswith("fx_") for ob in meshes)
    for ob in meshes:
        key = _plain(ob.name)
        row = rows.get(key)
        if key.startswith("fx_"):
            # Preserve the original transform hierarchy. The companion pass
            # can make these visible again if validated FX masks are supplied.
            if fx_collection is None:
                fx_collection = bpy.data.collections.new("特效面片 · " + (source or Path(manifest).stem))
                bpy.context.scene.collection.children.link(fx_collection)
            previous = list(ob.users_collection)
            fx_collection.objects.link(ob)
            for collection in previous:
                collection.objects.unlink(ob)
            if has_body:
                _hidden(ob, "fx", report)
            else:
                ob["naraka_fx"] = True
                report["warnings"].append("仅含特效面片，保留可见状态，未还原实时特效。")
            ob["naraka_prepared"] = True
            continue
        if legacy and lod == "highest" and key in ("cloth01_01_l1", "cloth02_01_l1"):
            part = key.split("_")[0]
            if part + "_cb" in rows and part + "_billboard" in rows:
                _hidden(ob, "lod", report)
                ob["naraka_prepared"] = True
                continue
        if ob.data.users > 1:
            ob.data = ob.data.copy()
        card = 0
        info = row.get("Billboard") if row else None
        if info and not ob.get("naraka_billboards"):
            try:
                report["billboards"] += _expand(ob, info)
            except (ValueError, TypeError, KeyError, IndexError, RuntimeError, OverflowError) as error:
                report["warnings"].append(f"{ob.name} 未展开 · {error}")
        elif "billboard" in key and not ob.get("naraka_billboards") and all(
                face.area < 1e-15 for face in ob.data.polygons):
            report["warnings"].append(f"{ob.name} 缺少饰片角点记录，请使用新版工作台重新导出。")
        if ob.get("naraka_billboards"):
            card = 2 if "UV2" in ob.data.uv_layers else 1
        expected = (row.get("SubmeshMaterials") or []) if row else []
        for i, slot in enumerate(ob.material_slots):
            if not slot.material:
                continue
            name = slot.material.name
            if i < len(expected) and expected[i] and _plain(expected[i]) == _plain(name):
                name = expected[i]
            material_key = _plain(name)
            cache_key = (material_key, card)
            if cache_key not in materials:
                source_mat = unity.get(material_key, {})
                textures = _tex_slots(fbx.get(material_key, {}), source_mat, files)
                try:
                    materials[cache_key] = _material(name, textures, source_mat, card, ctx)
                except (ValueError, TypeError, RuntimeError, KeyError, IndexError, OSError) as error:
                    report["warnings"].append(f"{name} 保留原材质 · {error}")
                    materials[cache_key] = None
            if materials[cache_key]:
                slot.material = materials[cache_key]
        ob["naraka_prepared"] = True
    report["warnings"] = list(dict.fromkeys(report["warnings"]))
    return report

