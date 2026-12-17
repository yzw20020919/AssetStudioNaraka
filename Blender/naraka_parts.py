"""Attach validated NARAKA outfit companions without replacing the target rig or body."""
import hashlib
import json
from pathlib import Path
import re

import bpy
from mathutils import Matrix
import numpy as np


_HEAD = "gMan Head"
_NECK = "gMan Neck"
_PROFILES = {"土御门胡桃": "onmyoji", "迦南": "hanhaimomin", "南宫锦": "fengzhao", "妖刀姬": "yaodaoji"}


def _name(obj):
    return re.sub(r"\.\d{3,}$", "", obj.name)


def _role(obj):
    name = _name(obj).lower()
    if name.startswith(("hair", "scalp")):
        return "hair"
    if name.startswith(("face", "eyes", "eyelash", "eyebrow")) or name.endswith(("· 脸", "· 双眼", "· 眉睫")):
        return "face"
    if name.endswith("· 左前臂钩锁"):
        return "guard"
    return None


def _pair(path):
    """Only a verified same-stem sidecar may identify a separate head or hair mesh."""
    if not path.is_file() or path.suffix.lower() not in (".blend", ".fbx", ".json"):
        raise ValueError("补件须为本地 .blend、.fbx 或配套的 .json 文件。")
    sidecar = path.with_suffix(".json")
    if not sidecar.exists():
        return path, {}
    meta = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    if meta.get("file")==path.name and path.suffix.lower()==".blend" and meta.get("sha256"):
        meta.update(BlendFile=meta["file"], BlendSha256=meta["sha256"], Source={"Name":meta.get("id","")})
    if path.suffix.lower() == ".json":
        path = sidecar.with_suffix(".blend" if meta.get("BlendFile") and meta.get("BlendSha256") else ".fbx")
    field = "Blend" if path.suffix.lower() == ".blend" else "Fbx"
    if field == "Blend" and not meta.get("BlendFile"):
        return path, {}
    if meta.get(field + "File") != path.name:
        raise ValueError("补件清单和同名文件不匹配。")
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if digest != str(meta.get(field + "Sha256", "")).lower():
        raise ValueError("补件的 SHA-256 与同名清单不匹配。")
    return path, meta


def _hero(meta):
    character = meta.get("Character")
    if character in _PROFILES:
        return _PROFILES[character]
    source = meta.get("Source") or {}
    name = source.get("Name", "") if isinstance(source, dict) else ""
    match = re.match(r"ch_[fm]_(.+?)(?:_(?:hair\d*|face|scalp))?_lv_", name, re.I)
    if match:
        return match[1].lower().split("_")[-1]
    return None


def _load(path):
    if path.suffix.lower() == ".blend":
        with bpy.data.libraries.load(str(path), link=False) as (available, requested):
            requested.objects = [n for n in available.objects if _part_name(n)]
        for obj in requested.objects:
            if obj and obj.type in {"MESH", "ARMATURE"}:
                parent = obj
                while parent:
                    if parent.name not in bpy.context.scene.objects:
                        bpy.context.scene.collection.objects.link(parent)
                    parent = parent.parent
    elif "fbx_import" in dir(bpy.ops.wm):
        bpy.ops.wm.fbx_import(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path), use_image_search=False)
    bpy.context.view_layer.update()


def _part_name(name):
    return name.lower().startswith(("body", "cloth", "fx_", "hair", "scalp", "face", "eyes",
                                    "eyebrow", "eyelash")) or " · " in name


def _rig(objects):
    rigs = [obj for obj in objects if obj.type == "ARMATURE"]
    if len(rigs) != 1 or not all(n in rigs[0].data.bones for n in (_HEAD, _NECK)):
        raise ValueError("需单一骨架且包含 gMan Head 和 gMan Neck。静态抓取脸不能直接合并。")
    return rigs[0]


def _point(arm, name):
    return arm.matrix_world @ arm.data.bones[name].head_local


def _alignment(src, dst):
    # Current exports use metres, early exports are 1/100. Do not guess rotations or proportions.
    a = _point(src, _HEAD) - _point(src, _NECK)
    b = _point(dst, _HEAD) - _point(dst, _NECK)
    if not a.length or not b.length:
        raise ValueError("无法根据头颈骨架确认比例。")
    scale = min((.01, 1., 100.), key=lambda x: abs(x - b.length / a.length))
    if (scale * a - b).length > .005 * b.length:
        raise ValueError("头颈关节坐标或比例不匹配。")
    return Matrix.Translation(_point(dst, _HEAD) - scale * _point(src, _HEAD)) @ Matrix.Scale(scale, 4)


def _values(collection, field, size, dtype=np.float32):
    data = np.empty(len(collection) * size, dtype=dtype)
    collection.foreach_get(field, data)
    return data.reshape(-1, size)


def _fit(source, target, transform):
    """Match positions and every loop index before reusing a UV layout or material."""
    a, b = source.data, target.data
    if not len(a.vertices) or len(a.vertices) != len(b.vertices) or len(a.polygons) != len(b.polygons):
        return None
    if not np.array_equal(_values(a.loops, "vertex_index", 1, np.int32),
                          _values(b.loops, "vertex_index", 1, np.int32)):
        return None
    m = np.array(target.matrix_world.inverted() @ transform @ source.matrix_world)
    p = _values(a.vertices, "co", 3) @ m[:3, :3].T + m[:3, 3]
    q = _values(b.vertices, "co", 3)
    if np.allclose(p, q, atol=1e-5, rtol=0):
        return False
    # A raw billboard consists of collapsed groups of four corner vertices.
    if "billboard" in target.name.lower() and len(p) % 4 == 0 and "UV1" in a.uv_layers:
        centers = p.reshape(-1, 4, 3).mean(axis=1, keepdims=True)
        if np.allclose(centers, q.reshape(-1, 4, 3), atol=1e-5, rtol=0):
            return p
    return None


def _transfer(source, target, expand):
    src = source.data
    me = target.data
    if me.users > 1:
        target.data = me = me.copy()
    if expand is not False:
        me.vertices.foreach_set("co", np.ascontiguousarray(expand, dtype=np.float32).ravel())
        target["naraka_billboards"] = len(expand) // 4
        me.update()
        me.normals_split_custom_set([n.vector[:] for n in src.corner_normals])
    for layer in src.uv_layers:
        dest = me.uv_layers.get(layer.name) or me.uv_layers.new(name=layer.name, do_init=False)
        dest.data.foreach_set("uv", _values(layer.data, "uv", 2).ravel())
    me.uv_layers.active = me.uv_layers[src.uv_layers.active.name]
    me.uv_layers.active.active_render = True
    me.materials.clear()
    me.materials.append(source.active_material)
    me.update()
    if _name(target).startswith("fx_") and not source.hide_render:
        target.hide_render = False
        target.hide_viewport = False
        target.hide_set(False)
    target["naraka_reference_material"] = source.active_material.name


def _bones(src, dst, parts, transform):
    """Validate the full weighted chain, including intermediate non-deforming bones."""
    needed = set()
    available = src.data.bones
    for ob in parts:
        groups = {g.index: g.name for g in ob.vertex_groups if g.name in available}
        if ob.find_armature() != src or not groups or ob.constraints:
            raise ValueError(f"{ob.name} 缺少可验证的蒙皮，或包含额外约束。")
        for v in ob.data.vertices:
            if not any(g.group in groups and g.weight > 0 for g in v.groups):
                raise ValueError(f"{ob.name} 存在无权重顶点。")
        for name in groups.values():
            bone = available[name]
            while bone and bone.name not in needed:
                needed.add(bone.name)
                bone = bone.parent
    tolerance = (_point(dst, _HEAD) - _point(dst, _NECK)).length * .01
    missing = []
    for bone in available:
        if bone.name not in needed:
            continue
        if bone.name in dst.data.bones:
            delta = transform @ _point(src, bone.name) - _point(dst, bone.name)
            if delta.length > tolerance:
                raise ValueError(f"共享骨骼 {bone.name} 的绑定位置不匹配。")
        elif bone.parent is None or bone.name.startswith("gMan "):
            raise ValueError(f"缺少对应的主骨骼 {bone.name}。")
        else:
            missing.append(bone)
    return missing


def _add_bones(src, dst, bones, transform):
    if not bones:
        return
    m = dst.matrix_world.inverted() @ transform @ src.matrix_world
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = dst
    dst.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    table = dst.data.edit_bones
    created = []
    try:
        for b in bones:
            e = table.new(b.name)
            created.append(e.name)
            e.head = m @ b.head_local
            e.tail = m @ b.tail_local
            e.align_roll(m.to_3x3() @ b.z_axis)
            e.use_deform = b.use_deform
            e.inherit_scale = b.inherit_scale
        for b in bones:
            table[b.name].parent = table[b.parent.name]
    except Exception:
        for name in reversed(created):
            table.remove(table[name])
        raise
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")


def _bind(obj, target, transform, label):
    world = transform @ obj.matrix_world
    obj.parent = target
    obj.parent_type = "OBJECT"
    obj.matrix_parent_inverse = target.matrix_world.inverted()
    obj.matrix_world = world
    for mod in obj.modifiers:
        if mod.type == "ARMATURE":
            mod.object = target
    obj["naraka_companion"] = label
    obj.hide_render = False
    obj.hide_set(False)


def _merge(objects, current, path, metadata, sidecar, report):
    src, dst = _rig(current), _rig(objects)
    transform = _alignment(src, dst)
    incoming = {_name(o): o for o in current if o.type == "MESH"}
    existing = {_name(o): o for o in objects if o.type == "MESH"}
    if not any(n.startswith(("body", "cloth")) for n in existing):
        raise ValueError("当前模型不是角色衣装。")
    hero, other = _hero(metadata), _hero(sidecar)
    if hero and other and hero != other:
        raise ValueError("角色标识不一致，不会套用其他角色的配件。")
    # Standalone profiles require verified identity. A full reference additionally
    # has to match the imported skin and costume in the same coordinate system.
    outfit = [n for n in incoming if n.startswith(("body", "cloth"))]
    matched = {}
    if outfit:
        for name in incoming.keys() & existing.keys():
            if _role(incoming[name]):
                continue
            fit = _fit(incoming[name], existing[name], transform)
            if fit is not None:
                matched[name] = fit
        if "body" not in matched or not any(n.startswith("body0") and "billboard" not in n for n in matched):
            raise ValueError("参考身体和衣装的顶点、面序或坐标不一致。")
        ref_cab = incoming["body"].get("CAB")
        source = metadata.get("Source")
        if ref_cab and isinstance(source, dict) and source.get("Source") and source["Source"] != ref_cab:
            raise ValueError("衣装源 CAB 标识与参考工程不一致。")
    elif not hero or hero != other:
        raise ValueError("不能核对独立部件的角色，请提供带 SHA-256 的配套清单。")
    present = {_role(o) for o in existing.values()}
    add = [o for name, o in sorted(incoming.items()) if _role(o) and _role(o) not in present
           and name not in existing and (_role(o) != "guard" or outfit)]
    if not add and not matched:
        raise ValueError("未发现缺失且可验证的发型或面部配件。")
    missing = _bones(src, dst, add, transform)
    bones = [b.name for b in missing]
    _add_bones(src, dst, missing, transform)
    for obj in add:
        _bind(obj, dst, transform, path.name)
        objects.append(obj)
        report["added"].append(obj.name)
    report["bones"].extend(bones)
    if path.suffix.lower() == ".blend":
        for name, fit in sorted(matched.items()):
            part = incoming[name]
            if name.startswith("fx_") and part.hide_render:
                continue
            if len(part.data.materials) == 1 and part.active_material and part.data.uv_layers.active:
                _transfer(part, existing[name], fit)
                if part.get("piece") and part.active_material.get("zone"):
                    existing[name]["piece"]=part["piece"]
                    if part.get("SS1_mask"):
                        existing[name]["SS1_mask"]=part["SS1_mask"]
                report["materials"].append(name)
                if fit is not False:
                    report["expanded"].append(name)
        # Preserve the native colour tables only for the matching, verified reference.
        # Do not copy or execute any embedded Python.
        if (matched and sidecar.get("id")=="ch_f_ming_weiqing_lv_ss1"
                and sidecar.get("BlendSha256") and metadata.get("Source",{}).get("Name")==sidecar["id"]):
            names=("SS1_Default.json","SS1_Palettes.json")
            with bpy.data.libraries.load(str(path), link=False) as (available, requested):
                requested.texts=[n for n in names if n in available.texts and n not in bpy.data.texts]
            for text in requested.texts:
                if text:
                    text.use_module=False
                    text.use_fake_user=True
            if not all(n in bpy.data.texts for n in names):
                report["warnings"].append("缺少魏轻原色表或复位数据。")
    bpy.context.view_layer.update()


def _snapshot():
    return {name: set(getattr(bpy.data, name)) for name in
            ("objects", "meshes", "armatures", "materials", "node_groups", "images", "actions")}


def _release(keep, snapshot):
    for obj in set(bpy.data.objects) - snapshot["objects"] - set(keep):
        bpy.data.objects.remove(obj, do_unlink=True)
    # Discard only unused blocks imported by this call. Never purge the user's other data.
    for name, old in snapshot.items():
        if name == "objects":
            continue
        blocks = getattr(bpy.data, name)
        for block in set(blocks) - old:
            if block.users == 0:
                blocks.remove(block)


def assemble(objects, manifest, metadata, companion):
    """Append compatible parts to the caller's list and return a JSON-ready summary."""
    report = dict(status="skipped", added=[], materials=[], expanded=[], bones=[], warnings=[])
    if not companion:
        return report
    if bpy.context.mode != "OBJECT":
        report["warnings"].append("请切换到物体模式再进行组装。")
        return report
    if not isinstance(objects, list):
        raise TypeError("objects must be a mutable list")
    paths = companion if isinstance(companion, (list, tuple)) else [companion]
    layer = bpy.context.view_layer
    for candidate in paths:
        before = _snapshot()
        active = layer.objects.active
        selected = list(bpy.context.selected_objects)
        try:
            path, sidecar = _pair(Path(candidate).resolve())
            if path in (Path(manifest).resolve(), Path(manifest).resolve().with_suffix(".fbx")):
                raise ValueError("不能将当前模型用作自己的补件。")
            _load(path)
            current = set(bpy.data.objects) - before["objects"]
            _merge(objects, current, path, metadata, sidecar, report)
        except (OSError, RuntimeError, KeyError, TypeError, ValueError, AttributeError) as error:
            report["warnings"].append(f"{Path(candidate).name} 未能完整组装。{error}")
        finally:
            _release(objects, before)
            for obj in bpy.context.selected_objects:
                obj.select_set(False)
            for obj in selected:
                obj.select_set(True)
            layer.objects.active = active
            layer.update()
    if report["added"] or report["materials"]:
        report["status"] = "partial" if report["warnings"] else "assembled"
    elif report["warnings"]:
        report["status"] = "incompatible"
    return report

