bl_info = {
    "name": "永劫无间模型清单",
    "author": "Naraka Asset Desk",
    "version": (2, 0, 0),
    "blender": (4, 2, 0),
    "location": "文件 > 导入 > 永劫无间模型清单 (.json)",
    "description": "校验单件 JSON 或分件清单.json，复装并合并同源骨架",
    "category": "Import-Export",
}

import hashlib
import json
from pathlib import Path
import re

import bpy
from bpy.props import StringProperty
from bpy_extras.io_utils import ImportHelper


SCHEMAS = (
    "NarakaAssetDesk.Model/1", "NarakaAssetDesk.BlenderReadback/1",
    "NarakaAssetDesk.FaceCapture/1", "NarakaAssetDesk.FacePreset/1", "NarakaAssetDesk.Hair/1",
)


def checked_file(directory, name):
    # Keep Windows drive paths, alternate data streams and separators out on all platforms.
    if not name or name in (".", "..") or any(c in name for c in '/\\:\0'):
        raise ValueError("文件名必须指向清单所在目录内的普通文件。")
    path = directory / name
    if path.resolve() != path:
        raise ValueError(f"文件链接重定向了模型清单或 FBX：{name}")
    if not path.is_file():
        raise ValueError(f"缺少文件：{name}")
    return path


def verified_model(filepath):
    selection = Path(filepath)
    if selection.suffix.lower() != ".json":
        raise ValueError("请选择模型对应的 JSON 清单。")
    directory = selection.parent.resolve(strict=True)
    manifest = checked_file(directory, selection.name)
    with manifest.open(encoding="utf-8-sig") as stream:
        metadata = json.load(stream)
    if not isinstance(metadata, dict) or metadata.get("Schema") not in SCHEMAS:
        raise ValueError("此 JSON 不是受支持的模型清单。")

    name = metadata.get("FbxFile")
    if not isinstance(name, str) or name[:-4] != selection.stem or name[-4:].lower() != ".fbx":
        raise ValueError("FbxFile 必须是与所选 JSON 同名、同目录的 FBX 文件名。")
    digest = metadata.get("FbxSha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("模型清单缺少有效的 FbxSha256。")
    fbx = checked_file(directory, name)
    with fbx.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != digest.lower():
        raise ValueError(f"FBX 的 SHA-256 与清单不匹配：{name}")
    return manifest, fbx, actual


def _check_rig(master, other):
    if set(master.data.bones.keys()) != set(other.data.bones.keys()):
        raise ValueError("分件骨骼名称不匹配")
    for bone in other.data.bones:
        base = master.data.bones[bone.name]
        if getattr(base.parent, "name", None) != getattr(bone.parent, "name", None):
            raise ValueError("分件骨骼层级不匹配 " + bone.name)
        diff = master.matrix_world @ base.matrix_local - other.matrix_world @ bone.matrix_local
        if max(abs(x) for row in diff for x in row) > 1e-5:
            raise ValueError("分件骨骼静置矩阵不匹配 " + bone.name)


def assemble_manifest(path):
    """Verify every file first, then merge identical rest rigs from this import only."""
    folder = path.parent.resolve(strict=True)
    rows = json.loads(checked_file(folder,path.name).read_text("utf-8-sig"))
    if not isinstance(rows,list) or not rows:
        raise ValueError("分件清单格式错误或为空")
    parts = {}
    for row in rows:
        if not isinstance(row,dict) or row.get("error"):
            raise ValueError("清单中有导出失败的分件，建议逐件导入合格的 JSON")
        name = row.get("file")
        if not isinstance(name,str) or not name.lower().endswith(".fbx") or name in parts:
            raise ValueError("分件路径无效或重复")
        target = checked_file(folder,name)
        doc,fbx,digest = verified_model(target.with_suffix(".json"))
        if digest != row.get("sha256"):
            raise ValueError("分件清单与模型不匹配 " + name)
        data = json.loads(doc.read_text("utf-8-sig"))
        bones = data.get("Armatures") or []
        if not isinstance(bones,list) or len(bones)>1 or (bones and not isinstance(bones[0],dict)):
            raise ValueError("分件骨架记录不正确 " + name)
        rig = bones[0].get("Name") if bones else None
        if bones and not isinstance(rig,str):
            raise ValueError("分件骨架名称无效 " + name)
        parts[name]=(doc,fbx,digest,rig)
    masters = {}
    before = set(bpy.data.objects)
    try:
        for doc,fbx,digest,rig in parts.values():
            previous = set(bpy.data.objects)
            if "fbx_import" in dir(bpy.ops.wm):
                bpy.ops.wm.fbx_import(filepath=str(fbx),use_anim=False)
            else:
                bpy.ops.import_scene.fbx(filepath=str(fbx),use_image_search=False,use_anim=False)
            bpy.context.view_layer.update()
            added = set(bpy.data.objects)-previous
            meshes = [o for o in added if o.type=="MESH"]
            arms = [o for o in added if o.type=="ARMATURE"]
            if len(meshes)!=1 or len(arms)!=int(rig is not None):
                raise ValueError("导入的分件或骨架数量异常 " + fbx.name)
            obj = meshes[0]
            obj["naraka_manifest"] = doc.name
            obj["naraka_fbx_sha256"] = digest
            if rig is None:
                continue
            arm = arms[0]
            if rig not in masters:
                masters[rig] = arm
                continue
            main = masters[rig]
            _check_rig(main,arm)
            world = obj.matrix_world.copy()
            if obj.parent==arm:
                obj.parent = main
                obj.matrix_world = world
            for modifier in obj.modifiers:
                if modifier.type=="ARMATURE" and modifier.object==arm:
                    modifier.object = main
            block = arm.data
            bpy.data.objects.remove(arm,do_unlink=True)
            if not block.users:
                bpy.data.armatures.remove(block)
        bpy.context.view_layer.update()
    except Exception:
        for obj in set(bpy.data.objects)-before:
            bpy.data.objects.remove(obj,do_unlink=True)
        raise
    return len(parts),len(masters)


class IMPORT_SCENE_OT_naraka_model(bpy.types.Operator, ImportHelper):
    bl_idname = "import_scene.naraka_model"
    bl_label = "导入永劫无间模型清单"
    bl_options = {"UNDO"}
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        try:
            path=Path(bpy.path.abspath(self.filepath))
            if path.name=="分件清单.json":
                count,rigs=assemble_manifest(path)
                self.report({"INFO"},f"已复装 {count} 件，保留 {rigs} 套骨架")
                return {"FINISHED"}
            manifest, fbx, digest = verified_model(path)
        except (OSError, ValueError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}

        previous = set(bpy.data.objects)
        try:
            if "fbx_import" in dir(bpy.ops.wm):
                result = bpy.ops.wm.fbx_import(filepath=str(fbx))
            else:
                result = bpy.ops.import_scene.fbx(filepath=str(fbx), use_image_search=False)
        except (RuntimeError, OSError) as error:
            self.report({"ERROR"}, f"Blender 读取 FBX 失败：{error}")
            return {"CANCELLED"}
        imported = set(bpy.data.objects) - previous
        if "FINISHED" not in result or not imported:
            self.report({"ERROR"}, f"Blender 未导入模型对象：{fbx.name}")
            return {"CANCELLED"}

        # The native FBX importer owns vertex order, weights and bind poses.
        # Both sidecar schemas may describe other index spaces and external source paths.
        for obj in imported:
            obj["naraka_manifest"] = manifest.name
            obj["naraka_fbx_sha256"] = digest
        self.report({"INFO"}, f"已校验 {fbx.name}，导入 {len(imported)} 个对象。")
        return {"FINISHED"}


def menu_import(self, context):
    self.layout.operator(IMPORT_SCENE_OT_naraka_model.bl_idname, text="永劫无间模型清单 (.json)")


def register():
    bpy.utils.register_class(IMPORT_SCENE_OT_naraka_model)
    bpy.types.TOPBAR_MT_file_import.append(menu_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu_import)
    bpy.utils.unregister_class(IMPORT_SCENE_OT_naraka_model)


if __name__ == "__main__":
    register()
