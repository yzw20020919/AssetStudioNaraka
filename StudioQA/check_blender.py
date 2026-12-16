"""Run with Blender --background --factory-startup --disable-autoexec --python-exit-code 5 -P check_blender.py -- [folder]"""
from pathlib import Path
import json, runpy, sys
import bpy
from mathutils import Vector
root = Path(sys.argv[sys.argv.index("--")+1])
addon = runpy.run_path(r"E:\Game\3D\AssetStudioNaraka\Blender\import_naraka_model.py")
addon["register"]()
summary = []
for form, expected, count in [("A", 10, 36744), ("B",8,28727)]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    models = list((root / form).rglob("*.fbx"))
    assert len(models) == 1
    fbx=models[0]
    manifest = fbx.with_suffix(".json")
    assert bpy.ops.import_scene.naraka_model(filepath=str(manifest)) == {"FINISHED"}
    bpy.context.view_layer.update()
    mesh = [o for o in bpy.context.scene.objects if o.type=="MESH"]
    arm = [o for o in bpy.context.scene.objects if o.type=="ARMATURE"]
    weighted = sum(any(g.weight > 1e-6 for g in v.groups) for o in mesh for v in o.data.vertices)
    n = sum(len(o.data.vertices) for o in mesh)
    triangles = sum(len(o.data.polygons) for o in mesh)
    z = [(o.matrix_world @ Vector(p)).z for o in mesh for p in o.bound_box]
    size = max(z)-min(z)
    assert len(mesh)==expected and n==count and weighted==n and len(arm)==1 and 1.7<size<1.9, (len(mesh), n, weighted, len(arm), size)
    assert all(len(o.data.uv_layers)>0 for o in mesh)
    textures = {n.image.name for mat in bpy.data.materials if mat.node_tree for n in mat.node_tree.nodes if n.type=="TEX_IMAGE" and n.image and n.image.size[0]>0}
    assert len(textures)>=3
    stats = dict(form=form,fbx=fbx.name, meshes=len(mesh),vertices=n,weighted=weighted,bones=len(arm[0].data.bones), faces=triangles, height_m=round(size,5), linked_images=sorted(textures))
    print("PASS",stats)
    summary.append(stats)
(root/"Blender回读检查.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2), encoding="utf8")
addon["unregister"]()

