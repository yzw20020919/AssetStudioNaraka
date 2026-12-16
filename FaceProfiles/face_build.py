"""Export an identified NARAKA face preset for Blender and FBX from the official November 2026 asset data."""

import json, gzip, sys, math
from pathlib import Path
import bpy
from mathutils import Matrix, Vector, Quaternion

w = Path(__file__).parent
source = w / "shared_templates"


def load_gz(name):
    with gzip.open(source / name, "rt", encoding="utf8") as f:
        return json.load(f)


profile = sys.argv[-1] if "--" in sys.argv else "female_asian_onmyoji"
if profile not in json.loads((w / "profiles.json").read_text("utf8")).values():
    raise ValueError("Unsupported face preset: " + profile)
data = load_gz("source.gz")
avatar = load_gz("avatar.gz")
preset = json.loads((source / (profile + ".json")).read_text("utf8"))


def v3(d):
    return Vector([d[x] for x in "xyz"])


def quat(d):
    return Quaternion([d[x] for x in "wxyz"]).normalized()


def columns(d):
    return Matrix([[d["c" + str(c)][r] for c in range(4)] for r in "xyzw"])


def cells(d):
    return Matrix([[d[f"e{r}{c}"] for c in range(4)] for r in range(4)])


def ident():
    return Quaternion((1, 0, 0, 0))


def maxdiff(a, b):
    return max(abs(a[i][j] - b[i][j]) for i in range(4) for j in range(4))


bones = avatar["m_AvatarBones"]
ctr = {c["controlID"]: c for c in avatar["m_FaceControls"]}
roots = avatar["m_RootBoneIndices"]
begin = columns(avatar["m_HeadBoneMatrix"])
localBind = [
    (
        v3(b["m_BindLocalPosition"]),
        quat(b["m_BindLocalRotation"]["value"]),
        v3(b["m_BindLocalScale"]),
    )
    for b in bones
]


def global_matrices(local):
    out = [None] * len(local)

    def walk(i, parent):
        out[i] = parent @ Matrix.LocRotScale(*local[i])
        for child in bones[i]["m_Children"]:
            walk(child, out[i])

    for i in roots:
        walk(i, begin)
    assert all(m is not None for m in out)
    return out


neutral = global_matrices(localBind)
inv = [columns(m) for m in avatar["m_AvatarBoneBindPoses"]]
err = max(maxdiff(m @ b, Matrix.Identity(4)) for m, b in zip(neutral, inv))
print("neutralError", err)
assert err < 0.0001
parts = data["meshes"]


# Both preset values are identical for every mapped geometric control on this character.
def corrected():
    dpos = [Vector() for _ in bones]
    dscale = [Vector() for _ in bones]
    drot = [ident() for _ in bones]
    chosen = {}
    for p in preset["controls"]:
        m = p["controlMapping"]
        if not m:
            continue
        v, v2 = p["values"]
        assert v == v2 and -1.0001 <= v <= 1.0001
        cid, axis = m["control"], m["axis"]
        assert ctr[cid]["name"] == m["controlName"]
        key = (cid, axis)
        if key in chosen:
            assert chosen[key] == v
        chosen[key] = v
    for (cid, index), value in sorted(chosen.items()):
        ax = ctr[cid][("xAxis", "yAxis", "zAxis")[index]]
        if value == 0 or not ax["enabled"]:
            continue
        for b in ax["maxPoint" if value > 0 else "minPoint"]["bonePoses"]:
            i = b["boneIndex"]
            t = abs(value)
            dpos[i] += v3(b["localPosition"]) * t
            dscale[i] += v3(b["localScale"]) * t
            drot[i] = drot[i] @ ident().slerp(quat(b["localRotation"]), t)
    out = global_matrices(
        [
            (p + dpos[i], q @ drot[i], s + dscale[i])
            for i, (p, q, s) in enumerate(localBind)
        ]
    )
    return [m @ ib for m, ib in zip(out, inv)]


T = corrected()


def deformed(d, xf):
    result = []
    verts = d["m_VertexData"]
    oc = d["m_AvatarBoneOffsetCount"]
    pairs = d["m_AvatarBoneWeights"]
    for i, src in enumerate(verts):
        v = v3(src["position"])
        dv = Vector()
        off, count = oc[i * 2 : i * 2 + 2]
        assert off + count <= len(pairs)
        for pair in pairs[off : off + count]:
            dv += (xf[pair["m_BoneIndex"]] @ v - v) * pair["m_Weight"]
        result.append(v + dv)
    return result


import hashlib, shutil, os
from mathutils import Euler

character = preset["character"]
destroot = Path(os.environ.get("NARAKA_FACE_OUTPUT", str(Path.cwd() / "角色面部")))
destroot.mkdir(parents=True, exist_ok=True)
import tempfile, atexit

dest = Path(tempfile.mkdtemp(prefix=".naraka-face-", dir=destroot))
atexit.register(shutil.rmtree, dest, ignore_errors=True)
stem = character + "_面部"
tex = dest / "textures"
tex.mkdir(exist_ok=True)


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


hero_key = profile.split("female_asian_", 1)[1]
images = []
for filename in ("common.json", "cosmetics.json"):
    for item in json.loads((source / filename).read_text("utf8")):
        name = item["name"]
        if (
            name.startswith("female_eyeshadow_")
            and name != "female_eyeshadow_" + hero_key + "_d"
        ):
            continue
        src = source / (name + ".png")
        im = tex / src.name
        shutil.copyfile(src, im)
        item["file"] = im.relative_to(dest).as_posix()
        images.append(item)
bpy.ops.wm.read_factory_settings(use_empty=True)
arm_data = bpy.data.armatures.new(character)
arm = bpy.data.objects.new(character + "_面部骨架", arm_data)
bpy.context.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
arm.select_set(True)
bind = {}
tid2name = {}
for m in parts:
    for tid, name, bi in zip(m["boneIds"], m["boneNames"], m["data"]["m_BindPoses"]):
        mat = cells(bi).inverted()
        if name in bind:
            assert maxdiff(bind[name], mat) < 0.001
        bind[name] = mat
        tid2name[tid] = name
bpy.ops.object.mode_set(mode="EDIT")
for name, mat in bind.items():
    e = arm_data.edit_bones.new(name)
    e.head = (0, 0, 0)
    e.tail = (0, 0.012, 0)
    e.matrix = mat
    e.length = 0.012
for tid, name in tid2name.items():
    parent = data["transforms"][tid]["parentId"]
    while parent != "0" and parent not in tid2name:
        parent = data["transforms"][parent]["parentId"]
    if parent in tid2name:
        arm_data.edit_bones[name].parent = arm_data.edit_bones[tid2name[parent]]
bpy.ops.object.mode_set(mode="OBJECT")
arm.display_type = "WIRE"
arm.hide_render = True
mat_names = {
    "face": "female_face01_d",
    "eyelash": "female_eyelash01_d",
    "eyes": "female_eye01_d",
}
if (source / "generic_eye_preview.png").exists():
    shutil.copyfile(source / "generic_eye_preview.png", tex / "generic_eye_preview.png")
report = []
source_weights = {
    'avatarBoneNames': [bone['m_Name'] for bone in bones],
    'avatarInverseBindMatrices': avatar['m_AvatarBoneBindPoses'],
}
for m in parts:
    d = m["data"]
    name = d["m_MeshName"]
    base = name.split("_", 1)[0]
    verts = [v3(v["position"]) for v in d["m_VertexData"]]
    positions = deformed(d, T)
    inds = d["m_Indices"]
    faces = [tuple(inds[i : i + 3]) for i in range(0, len(inds), 3)]
    nc = 0
    for i, j, k in faces:
        normal = (verts[j] - verts[i]).cross(verts[k] - verts[i])
        if normal.length_squared > 1e-14:
            nc += 1 if normal.dot(v3(d["m_VertexData"][i]["normal"])) > 0 else -1
    if nc < 0:
        faces = [(i, k, j) for i, j, k in faces]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(positions, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    uvsets = (
        [d["m_UVData"]]
        if d["m_UVData"]
        else [[x[key] for x in d["m_HairUVSetData"]] for key in ("uv0", "uv1")]
    )
    for vi, uvdata in enumerate(uvsets):
        uv = mesh.uv_layers.new(name="UV" + str(vi))
        for l in mesh.loops:
            xy = uvdata[l.vertex_index]
            uv.data[l.index].uv = (xy["x"], xy["y"])
    for p in mesh.polygons:
        p.use_smooth = True
    obj.parent = arm
    mod = obj.modifiers.new("Face skin", "ARMATURE")
    mod.object = arm
    groups = [obj.vertex_groups.new(name=g) for g in m["boneNames"]]
    weights = d["m_AnimSkinData"]
    minsum = float("inf")
    maxsum = 0
    for i, entry in enumerate(weights):
        pair = {}
        ws = entry["boneWeight"]
        bs = entry["boneIndex"]
        for k in "xyzw":
            if ws[k] > 0:
                pair[bs[k]] = pair.get(bs[k], 0) + ws[k]
        for g, weight in pair.items():
            groups[g].add([i], weight, "REPLACE")
        minsum = min(minsum, sum(pair.values()))
        maxsum = max(maxsum, sum(pair.values()))
    assert 0.995 < minsum <= maxsum < 1.005
    obj.shape_key_add(name="Basis")
    neutral_key = obj.shape_key_add(name="Shared_Female_Neutral")
    for i, v in enumerate(verts):
        neutral_key.data[i].co = v
    neutral_key.value = 0
    mat = bpy.data.materials.new(base)
    mat.use_nodes = True
    mesh.materials.append(mat)
    shader = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    texname = (
        "generic_eye_preview"
        if base == "eyes" and (tex / "generic_eye_preview.png").exists()
        else mat_names[base]
    )
    path = tex / (texname + ".png")
    tx = mat.node_tree.nodes.new("ShaderNodeTexImage")
    im = bpy.data.images.load(str(path))
    im.name = path.name
    im.pack()
    im.filepath = "//" + path.relative_to(dest).as_posix()
    tx.image = im
    mat.node_tree.links.new(tx.outputs["Color"], shader.inputs["Base Color"])
    if base == "eyelash":
        mat.node_tree.links.new(tx.outputs["Alpha"], shader.inputs["Alpha"])
    shader.inputs["Roughness"].default_value = 0.28 if base == "eyes" else 0.6
    obj["SourcePathId"] = m["meshAssetPathId"]
    obj["preset"] = profile
    lens = [(a - b).length for a, b in zip(positions, verts)]
    mesh.calc_loop_triangles()
    report.append(
        {
            "mesh": name,
            "vertices": len(verts),
            "triangles": len(mesh.loop_triangles),
            "uvSets": len(uvsets),
            "boneCount": len(groups),
            "bones": m["boneNames"],
            "meshAssetPathId": m["meshAssetPathId"],
            "rendererPathId": m["rendererId"],
            "displayTexture": path.relative_to(dest).as_posix(),
            "minVertexWeightSum": minsum,
            "maxVertexWeightSum": maxsum,
            "meanPresetDisplacementMeters": sum(lens) / len(lens),
            "maxPresetDisplacementMeters": max(lens),
        }
    )
    source_weights[name] = {
        "boneNames": m["boneNames"],
        "bindPoses": d["m_BindPoses"],
        "animationVertexWeights": d["m_AnimSkinData"],
        "avatarBoneOffsetCount": d["m_AvatarBoneOffsetCount"],
        "avatarWeights": d["m_AvatarBoneWeights"],
    }
weights_path = dest / (stem + "_原始蒙皮.json.gz")
with gzip.open(weights_path, "wt", encoding="utf8") as f:
    json.dump(source_weights, f, separators=(",", ":"))
for sc in bpy.data.screens:
    for ar in sc.areas:
        if ar.type == "VIEW_3D":
            sp = ar.spaces.active
            sp.region_3d.view_location = (0, -0.04, 1.675)
            sp.region_3d.view_distance = 0.42
            sp.region_3d.view_rotation = Euler((math.pi / 2, 0, 0)).to_quaternion()
            sp.region_3d.view_perspective = "ORTHO"
            sp.shading.type = "MATERIAL"
            sp.overlay.show_overlays = False
bpy.ops.object.select_all(action="SELECT")
bpy.context.view_layer.objects.active = arm
bpy.context.preferences.filepaths.save_version = 0
blend = dest / (stem + ".blend")
fbx = dest / (stem + ".fbx")
bpy.ops.wm.save_as_mainfile(filepath=str(blend), relative_remap=False)
bpy.ops.export_scene.fbx(
    filepath=str(fbx),
    use_selection=True,
    object_types={"MESH", "ARMATURE"},
    bake_anim=False,
    path_mode="COPY",
    embed_textures=True,
    add_leaf_bones=False,
    use_custom_props=True,
)
meta = {
    "Schema": "NarakaAssetDesk.FacePreset/1",
    "FbxFile": fbx.name,
    "FbxSha256": sha(fbx),
    "BlendFile": blend.name,
    "BlendSha256": sha(blend),
    "Character": character,
    "Preset": preset,
    "SourceRelease": "2026-11-17-22-00 official global ZIP",
    "SourceURL": "https://d90na.gdl.easebar.com/global/green/Naraka_2026-11-17-22-00.zip",
    "SourceFaceBundle": "a/2/a2ddc57ac521814d",
    "SourceFaceCAB": "CAB-2de540b024d286a1456800de4cd6eb7a",
    "SourceFaceAssetPathId": data["faceAssetPathId"],
    "SourceFaceModel": "assets/res/character/female/face/model/ch_f_face_ui_data.asset",
    "PresetTable": "e/5/e50ef81ba77ae51a/avatar_face_custom_data_archive.bytes",
    "ControlTable": "e/5/e50ef81ba77ae51a/avatar_face_custom_config_data_archive.bytes",
    "AvatarDatabase": "assets/design/face_cosmetic/female_asian/ch_f_avatar_data.asset",
    "SourceWeightFile": weights_path.name,
    "SourceWeightFileSha256": sha(weights_path),
    "ArmatureBones": len(bind),
    "SourceSkin": "m_AnimSkinData and m_BindPoses, SkinnedMeshRenderer.m_Bones",
    "SourcePoseEvaluation": "252 mapped controls. Per-axis positive/negative bone offsets and shortest-path quaternion interpolation in the asset control order, with source per-vertex avatar bone weights and inverse bind poses. The runtime has not been compared vertex-for-vertex.",
    "NeutralBindMatrixMaxAbsoluteError": err,
    "Scope": "UI 面部包含脸、口腔局部、眼球和睫毛。面部原始蒙皮权重与捏脸权重另存 gzip。未附身体/头发/后脑；当前文件没有动画片段。默认显示本角色预设，Shared_Female_Neutral 形态键值 1 可还原基础脸。",
    "Appearance": "原模型 3 个材质共 17 个非空纹理槽，各 PPtr 已解析，原始通道图随附，见 SourceMaterialSlots。Blender 预览使用共有的预绘底色 female_face01_d；捏脸材质真实 _MainTex 为 female_face01_nielian_d。眼球预览用该材质实际 _MainTex 和 _IrisDiffuseTex 叠加，虹膜位置与最终颜色仅作预览。角色命名的独立眼影原图也随附。",
    "Meshes": report,
    "Textures": images,
    "SourceMaterialSlots": json.loads(
        (source / "material_refs.json").read_text("utf8")
    ),
}
(dest / (stem + ".json")).write_text(
    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf8"
)
suffix = 1
while True:
    target = destroot / (character if suffix == 1 else f"{character}_{suffix}")
    try:
        if target.exists():
            raise FileExistsError(target)
        dest.rename(target)
        break
    except FileExistsError:
        suffix += 1
print("DELIVERED", target / (stem + ".fbx"))
