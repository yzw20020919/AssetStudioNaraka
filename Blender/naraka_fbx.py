"""Create a separate portable FBX then validate its paired manifest in a fresh background scene."""
import hashlib
import json
from pathlib import Path
import tempfile

import bpy
import numpy as np


def _read(seq, key, width, dtype=np.float32):
    values = np.empty(len(seq) * width, dtype=dtype)
    seq.foreach_get(key, values)
    return values.reshape(-1, width)


def _texture_node(nodes, bsdf, normal):
    tex = nodes.get("NR_Normal" if normal else "NR_BaseColor")
    if tex and tex.type == "TEX_IMAGE":
        return tex
    link = bsdf.inputs["Normal" if normal else "Base Color"].links
    if not link:
        return None
    node = link[0].from_node
    if node.type == "NORMAL_MAP" and node.inputs["Color"].links:
        node = node.inputs["Color"].links[0].from_node
    return node if node.type == "TEX_IMAGE" else None


def _encode(image, path, normal, alpha, cutoff, packed_rg=False):
    """Bake only the portable RGB(A) channels, leaving the original image intact."""
    width, height = image.size
    if not width or not height:
        raise ValueError("找不到贴图 " + image.name)
    pixels = np.empty(len(image.pixels), dtype=np.float32)
    image.pixels.foreach_get(pixels)
    pixels = pixels.reshape(-1, 4)
    if normal:
        # BC5 stores two independent tangent channels. An XYZ image already has blue.
        if packed_rg or np.max(pixels[:, 2]) < .015:
            xy = pixels[:, :2] * 2. - 1.
            pixels[:, 2] = .5 + .5 * np.sqrt(np.maximum(0., 1. - np.sum(xy * xy, axis=1)))
        pixels[:, 3] = 1.
    elif cutoff is not None:
        pixels[:, 3] = pixels[:, 3] > cutoff
    elif not alpha:
        pixels[:, 3] = 1.
    tmp = bpy.data.images.new(path.stem, width, height, alpha=alpha, is_data=normal)
    try:
        tmp.colorspace_settings.name = "Non-Color" if normal else "sRGB"
        tmp.pixels.foreach_set(pixels.ravel())
        tmp.filepath_raw = str(path)
        tmp.file_format = "PNG"
        tmp.save()
    finally:
        bpy.data.images.remove(tmp)


def _portable(mat, folder, images, warnings):
    if not mat or not mat.node_tree:
        return mat
    nodes = mat.node_tree.nodes
    src = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if not src:
        return mat
    new = bpy.data.materials.new("FBX_" + mat.name)
    new.use_nodes = True
    tree = new.node_tree
    p = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
    link = tree.links.new
    for k in ("Base Color", "Roughness", "Metallic", "Alpha"):
        p.inputs[k].default_value = src.inputs[k].default_value
    for normal in (False, True):
        tex = _texture_node(nodes, src, normal)
        if not tex or not tex.image:
            continue
        # FBX importers commonly reset a weak normal strength to 1.0.
        if normal and (any(t in mat.name.lower() for t in ("face", "eye", "iris", "眼", "脸"))
                       or any(n.type == "NORMAL_MAP" and n.inputs["Strength"].default_value < .1 for n in nodes)):
            continue
        alpha = not normal and src.inputs["Alpha"].is_linked
        cutoff = None
        if alpha:
            node = src.inputs["Alpha"].links[0].from_node
            if node.type == "MATH" and node.operation == "GREATER_THAN" and not node.inputs[1].is_linked:
                cutoff = node.inputs[1].default_value
        packed_rg = bool(normal and (mat.get("naraka_nx_rg") or mat.get("naraka_bc5")))
        key = (tex.image, normal, alpha, cutoff, packed_rg)
        if key not in images:
            file = folder / ("tex_%03d_%s.png" % (len(images), "normal" if normal else "color"))
            try:
                if not normal and cutoff is None and (alpha or tex.image.depth == 24) and tex.image.packed_file and \
                        tex.image.packed_file.data.startswith(b"\x89PNG\r\n\x1a\n"):
                    file.write_bytes(tex.image.packed_file.data)
                else:
                    _encode(tex.image, file, normal, alpha, cutoff, packed_rg)
                digest = hashlib.sha256(file.read_bytes()).hexdigest()
                file = file.rename(folder / (file.stem + "_" + digest[:12] + ".png"))
                image = bpy.data.images.load(str(file), check_existing=False)
                image.colorspace_settings.name = "Non-Color" if normal else "sRGB"
                image.pack()
            except (ValueError, OSError, RuntimeError) as exc:
                warnings.append(f"{mat.name} 未嵌入 {tex.image.name}。{exc}")
                continue
            images[key] = (image, dict(Name=file.name, Source=tex.image.name,
                                      Sha256=digest, AlphaCutoff=cutoff,
                                      Type="Normal XYZ" if normal else "RGBA" if alpha else "RGB"))
        q = tree.nodes.new("ShaderNodeTexImage")
        q.image = images[key][0]
        q.location = (-580, -240 if normal else 180)
        if normal:
            n = tree.nodes.new("ShaderNodeNormalMap")
            n.location = (-250, -240)
            link(q.outputs["Color"], n.inputs["Color"])
            link(n.outputs[0], p.inputs["Normal"])
        else:
            link(q.outputs["Color"], p.inputs["Base Color"])
            if alpha:
                link(q.outputs["Alpha"], p.inputs["Alpha"])
    return new


def _capture(ob):
    mesh = ob.data
    mod = ob.find_armature()
    group = {g.index: g.name for g in ob.vertex_groups if mod and g.name in mod.data.bones}
    weights = [{group[g.group]: g.weight for g in v.groups if g.group in group and g.weight > 0}
               for v in mesh.vertices]
    mat = np.asarray(ob.matrix_world)
    pos = _read(mesh.vertices, "co", 3) @ mat[:3, :3].T + mat[:3, 3]
    return (weights, pos, _read(mesh.loops, "vertex_index", 1, np.int32),
            [_read(uv.data, "uv", 2) for uv in mesh.uv_layers])


def _validate(path, data, original, rigs):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if "fbx_import" in dir(bpy.ops.wm):
        bpy.ops.wm.fbx_import(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path), use_image_search=False)
    bpy.context.view_layer.update()
    scene = bpy.context.scene
    objs = {ob.name: ob for ob in scene.objects if ob.type == "MESH"}
    if objs.keys() != original.keys():
        raise ValueError("FBX 回读后网格列表不匹配。")
    read_rigs = [ob for ob in scene.objects if ob.type == "ARMATURE"]
    if len(rigs) != len(read_rigs):
        raise ValueError("FBX 回读后骨架数不匹配。")
    for arm in read_rigs:
        names = [b.name for b in arm.data.bones]
        if set(names) != rigs.get(arm.name):
            raise ValueError("FBX 回读后骨骼名称或数量不匹配。")
        data["Armatures"].append(dict(Name=arm.name, Bones=names))
    seen = {hashlib.sha256(im.packed_file.data).hexdigest() for im in bpy.data.images if im.packed_file}
    for item in data["Images"]:
        if item["Sha256"] not in seen:
            raise ValueError(f"FBX 回读未找到内嵌贴图 {item['Name']}")
    for name, obj in sorted(objs.items()):
        w0, p0, t0, uv0 = original[name]
        w, p, t, uv = _capture(obj)
        if len(w) != len(w0) or len(uv) != len(uv0) or not np.array_equal(t, t0):
            raise ValueError(f"{name} 回读顶点数、面序或 UV 层数不匹配。")
        weight_error = max((abs(a.get(k, 0.) - b.get(k, 0.)) for a, b in zip(w, w0) for k in a.keys() | b.keys()), default=0.)
        pos_error = float(np.linalg.norm(p - p0, axis=1).max(initial=0))
        uv_error = max((float(np.abs(a - b).max(initial=0)) for a, b in zip(uv, uv0)), default=0.)
        if weight_error > 1e-5 or pos_error > .00005 or uv_error > 1e-5:
            raise ValueError(f"{name} FBX 回读误差过大，权重 {weight_error}，位置 {pos_error}，UV {uv_error}。")
        data["Meshes"].append(dict(Name=name, VertexCount=len(w), WeightedVertices=sum(map(bool, w)),
                                   PolygonCount=len(obj.data.polygons), Triangles=len(obj.data.loop_triangles),
                                   UVLayers=[v.name for v in obj.data.uv_layers],
                                   Materials=[s.name for s in obj.material_slots],
                                   MaxWeightError=weight_error, MaxPositionError=pos_error, MaxUVError=uv_error))
    meshes = data["Meshes"]
    data["Validation"] = dict(Meshes=len(meshes), BoneCount=sum(map(len, rigs.values())),
                              Vertices=sum(r["VertexCount"] for r in meshes),
                              Triangles=sum(r["Triangles"] for r in meshes),
                              WeightedVertices=sum(r["WeightedVertices"] for r in meshes),
                              EmbeddedImages=len(data["Images"]),
                              MaxWeightError=max(r["MaxWeightError"] for r in meshes),
                              MaxPositionError=max(r["MaxPositionError"] for r in meshes),
                              MaxUVError=max(r["MaxUVError"] for r in meshes))


def _stage(path, meshes, arms):
    """Only pass the requested objects, including deliberately hidden rig objects."""
    members = meshes + arms
    bpy.context.view_layer.update()
    with bpy.context.temp_override(selected_objects=members, active_object=members[0]):
        result = bpy.ops.export_scene.fbx(filepath=str(path), use_selection=True,
            object_types={"MESH", "ARMATURE"}, bake_anim=False, path_mode="COPY",
            embed_textures=True, add_leaf_bones=False, use_mesh_modifiers=False)
    if "FINISHED" not in result:
        raise ValueError("Blender 未生成 FBX。")


def export(objects, path, source, report):
    """Run only after saving the blend file in a disposable background process."""
    if not bpy.app.background:
        raise RuntimeError("精修 FBX 回读仅可在独立后台进程执行。")
    path = Path(path).resolve()
    manifest = path.with_suffix(".json")
    if path.suffix.lower() != ".fbx" or path.exists() or manifest.exists():
        raise ValueError("请指定新的 FBX 输出路径，已有文件不会被覆盖。")
    path.parent.mkdir(parents=True, exist_ok=True)
    meshes = [o for o in objects if o.type == "MESH" and not o.hide_render
              and not o.get("naraka_lod") and not o.get("naraka_fx") and not o.name.lower().startswith("fx_")]
    if not meshes:
        raise ValueError("没有可导出的角色网格。")
    arms = list(dict.fromkeys(o.find_armature() for o in meshes if o.find_armature()))
    rigs = {arm.name: set(arm.data.bones.keys()) for arm in arms}
    data = dict(Schema="NarakaAssetDesk.BlenderReadback/1", FbxFile=path.name,
                Source=source.get("Source"), SourceFbxSha256=source.get("FbxSha256"),
                SourceBlendSha256=source.get("BlendSha256"),
                Description="精修 FBX，保留静态网格、骨架、权重及通用材质。特效、动画和复杂节点不随 FBX 导出。",
                ReadbackBlender=bpy.app.version_string, Processing=report, Images=[], Meshes=[],
                Armatures=[], Actions=[], Warnings=[])
    original = {}
    with tempfile.TemporaryDirectory(prefix=".fbx-", dir=path.parent) as tmp:
        folder = Path(tmp)
        staged = folder / "model.fbx"
        images, mats = {}, {}
        for ob in meshes:
            original[ob.name] = _capture(ob)
            for slot in ob.material_slots:
                mat = slot.material
                if mat not in mats:
                    mats[mat] = _portable(mat, folder, images, data["Warnings"])
                slot.link = "OBJECT"
                slot.material = mats[mat]
        data["Images"] = [info for _, info in images.values()]
        _stage(staged,meshes,arms)
        with staged.open("rb") as f:
            data["FbxSha256"] = hashlib.file_digest(f, "sha256").hexdigest()
        _validate(staged, data, original, rigs)
        doc = folder / "model.json"
        doc.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        staged.rename(path)
        try:
            doc.rename(manifest)
        except OSError:
            path.rename(staged)
            raise
    return data

