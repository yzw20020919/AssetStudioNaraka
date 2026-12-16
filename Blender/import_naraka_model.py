bl_info = {
    "name": "永劫无间模型清单",
    "author": "Naraka Asset Desk",
    "version": (1, 0, 0),
    "blender": (4, 2, 0),
    "location": "文件 > 导入 > 永劫无间模型清单 (.json)",
    "description": "校验模型清单与 FBX 的配对关系，再从 FBX 导入网格、骨架和蒙皮",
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


class IMPORT_SCENE_OT_naraka_model(bpy.types.Operator, ImportHelper):
    bl_idname = "import_scene.naraka_model"
    bl_label = "导入永劫无间模型清单"
    bl_options = {"UNDO"}
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        try:
            manifest, fbx, digest = verified_model(bpy.path.abspath(self.filepath))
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
