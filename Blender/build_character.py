"""Isolated Blender job. Read one verified model or local .blend, write derivatives only."""
from pathlib import Path
import argparse
import hashlib
import importlib.util
import json
import math
import os
import sys
import traceback

import bpy
from mathutils import Vector

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
# Use a private module name in background jobs. The installed import add-on can
# have the same filename, and Blender refreshes its module list on scene resets.
spec = importlib.util.spec_from_file_location('_naraka_verify', SCRIPTS / 'import_naraka_model.py')
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)
verified_model = verifier.verified_model
import naraka_closeup
import naraka_materials
import naraka_parts
import naraka_delivery


def read_scene(path):
    if path.suffix.lower() == '.blend':
        bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=True, use_scripts=False)
        if bpy.context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        items = [o for o in bpy.context.scene.objects if o.type in ('MESH','ARMATURE')]
        with path.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        return items, {'Schema':'Blender','Source':{'Name':path.stem},'BlendFile':path.name,'BlendSha256':sha}
    manifest, fbx, _ = verified_model(path.with_suffix('.json'))
    data = json.loads(manifest.read_text(encoding='utf-8-sig'))
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if 'fbx_import' in dir(bpy.ops.wm):
        result = bpy.ops.wm.fbx_import(filepath=str(fbx))
    else:
        result = bpy.ops.import_scene.fbx(filepath=str(fbx), use_image_search=False)
    if 'FINISHED' not in result:
        raise RuntimeError('Blender 无法读取 FBX')
    return list(bpy.context.scene.objects),data


def scene_setup(objects):
    sc = bpy.context.scene
    visible = [ob for ob in objects if ob.type=='MESH' and not ob.hide_render]
    if not visible:
        raise ValueError('没有可显示的模型网格')
    corners = [ob.matrix_world @ Vector(corner) for ob in visible for corner in ob.bound_box]
    lo,hi = [Vector(fn(v[i] for v in corners) for i in range(3)) for fn in (min,max)]
    ctr = (hi+lo)*.5
    side = max((hi-lo).z, (hi-lo).x*1.5, (hi-lo).y, .01)
    size = side/1.9
    helpers = bpy.data.collections.new('预览 · 摄影机与灯光')
    sc.collection.children.link(helpers)
    def point(data, pos, target):
        o = bpy.data.objects.new(data.name,data)
        helpers.objects.link(o)
        o.location = pos
        o.rotation_euler = (target-pos).to_track_quat('-Z','Y').to_euler()
        o.hide_set(True)
        return o
    camera = bpy.data.cameras.new('正面 · 材质检查')
    camera.type = 'ORTHO'
    camera.ortho_scale = side * 1.13
    camera.clip_end = max(100,side*10)
    camera.clip_start = max(.0001,side*.0001)
    sc.camera = point(camera,ctr+Vector((0,-5.8,.66))*size,ctr)
    for name,pos,power,radius,color in (
        ('主柔光',(-1.4,-2.4,2.05),108,1.72,(1,.97,.95)),
        ('补光',(1.4,-1.5,1.2),53,1.7,(.81,.89,1)),
        ('发丝轮廓光',(.65,1.1,1.7),124,1.4,(.73,.78,1)),
        ('眼部反光板',(-.27,-.85,1.03),5,.09,(1,1,1))):
        lamp = bpy.data.lights.new(name,'AREA')
        lamp.energy = power*size*size
        lamp.size = radius*size
        lamp.color = color
        point(lamp,ctr+Vector(pos)*size,ctr+Vector((0,0,.34))*size)
    sc.world = bpy.data.worlds.new('预览 · 柔光')
    sc.world.color = (.11,.13,.17)
    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 32
    sc.cycles.use_denoising = True
    sc.cycles.transparent_max_bounces = 24
    sc.render.resolution_percentage = 100
    sc.render.resolution_x,sc.render.resolution_y = 1120,1600
    sc.render.filepath = '//角色预览.png'
    if sc.view_settings.view_transform=='AgX':
        sc.view_settings.look='AgX - Medium High Contrast'
    sc.view_settings.exposure = -.12
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = max(visible,key=lambda ob:len(ob.data.vertices))
    for ob in objects:
        if ob.type=='ARMATURE':
            ob.show_in_front = True
            ob.hide_set(True)
    for scr in bpy.data.screens:
        for area in scr.areas:
            if area.type != 'VIEW_3D':
                continue
            v = area.spaces.active
            v.region_3d.view_location = ctr
            v.region_3d.view_rotation = sc.camera.rotation_euler.to_quaternion()
            v.region_3d.view_distance = side*1.85
            v.region_3d.view_perspective = 'ORTHO'
            v.clip_start = max(.0001,side*.0001)
            v.clip_end = max(100,side*10)
            v.overlay.show_floor = v.overlay.show_axis_x = v.overlay.show_axis_y = False
            v.overlay.show_cursor = v.overlay.show_relationship_lines = False
            v.shading.type = 'MATERIAL'
            v.shading.use_scene_lights = v.shading.use_scene_world = False


def generate(args):
    path = args.input.resolve(strict=True)
    args.output = args.output.resolve()
    if not bpy.app.background:
        raise RuntimeError('此脚本只用于独立后台进程')
    if args.output.exists() and any(args.output.iterdir()):
        raise FileExistsError('输出目录非空，无法安全写入')
    args.output.mkdir(parents=True,exist_ok=True)
    source_blend = path.suffix.lower()=='.blend'
    objects,meta = read_scene(path)
    notes = []
    info = {'SourceFile':path.name,'SourceSha256':meta.get('FbxSha256') or meta.get('BlendSha256'),
            'Companions':[c.name for c in args.companion], 'Warnings':notes}
    if not source_blend:
        manifest = path.with_suffix('.json')
        unresolved = sorted({s.get('Slot') or '(未命名槽)'
                             for mat in (meta.get('UnityDependencies') or {}).get('Materials') or []
                             for s in mat.get('TextureSlots') or []
                             if (s.get('Texture') or {}).get('Status') == 'unresolved'})
        info['UnresolvedTextureSlots'] = unresolved
        if unresolved:
            notes.append('未解析的贴图槽 ' + '、'.join(unresolved))
        mats = info['materials'] = naraka_materials.prepare(objects, manifest, meta)
        parts = info['assembly'] = naraka_parts.assemble(objects,manifest,meta,args.companion)
        mats['warnings'] = [w for w in mats['warnings'] if not any(
            w.startswith(n+' 缺少饰片角点记录') for n in parts['expanded'])]
        notes.extend(mats['warnings'])
        notes.extend(parts['warnings'])
        bpy.context.view_layer.update()
        scene_setup(objects)
    elif args.companion:
        notes.append('已有 Blender 工程沿用原场景，额外补件仅用于 FBX 清单导入。')
    detail = info['detail'] = naraka_closeup.refine(objects,args.level,args.area)
    notes.extend(detail['warnings'])
    if args.level and not detail['meshes'] and not detail['warnings']:
        notes.append('没有需要进一步细分的边。')
    bpy.context.view_layer.update()
    shown = [ob for ob in objects if ob.type=='MESH' and not ob.hide_render]
    info['VisibleMeshes'] = len(shown)
    info['Vertices'] = sum(len(o.data.vertices) for o in shown)
    info['Triangles'] = sum(len(o.data.loop_triangles) for o in shown)
    info['Bones'] = sum(len(o.data.bones) for o in objects if o.type=='ARMATURE')
    if not source_blend:
        bpy.data.orphans_purge(do_recursive=True)
    try:
        info['ProfileMaterials'] = naraka_delivery.profile(objects,path,meta,args.output,notes,
                                                           () if source_blend else args.companion)
    except Exception as error:
        notes.append('洗练配置未完整生成 '+str(error))
    for image in bpy.data.images:
        if image.users and image.source=='FILE' and not image.packed_file:
            try:
                if not image.size[0]:
                    raise ValueError('贴图读取失败')
                image.pack()
            except (RuntimeError,ValueError,OSError):
                notes.append('未能内嵌贴图 '+image.name)
    info['PackedImages'] = sum(1 for img in bpy.data.images if img.packed_file)
    info['Billboards'] = sum(int(o.get('naraka_billboards',
        len(o.data.vertices)//4 if 'billboard' in o.name.lower() and 'UV1' in o.data.uv_layers
        and all(p.area>0 for p in o.data.polygons) else 0)) for o in shown)
    tag = '近景'+str(args.level) if args.level else '材质'
    label = path.stem.removesuffix('_材质还原')
    if len(label)>38:
        label = label[:30].rstrip('_')+'_'+info['SourceSha256'][:10]
    base = args.output / (label+'_'+tag+'.blend')
    bpy.context.preferences.filepaths.save_version = 0
    bpy.context.scene['近景细分'] = str(len(detail['meshes']))+' 件 · '+str(args.level)+' 级'
    bpy.context.scene['来源文件'] = path.name
    if 'FINISHED' not in bpy.ops.wm.save_as_mainfile(filepath=str(base),compress=True,relative_remap=source_blend):
        raise RuntimeError('Blender 工程保存失败')
    info['BlendFile'] = base.name
    if args.channels:
        try:
            info['OriginalImages'] = naraka_delivery.channels(path,meta,args.output,notes)
        except Exception as error:
            notes.append('原始通道未完整输出 '+str(error))
    if args.split:
        try:
            info['Split'] = naraka_delivery.pieces(objects,args.output,meta,notes)
        except Exception as error:
            traceback.print_exc()
            notes.append('分件导出未完成 '+str(error))
    if not args.no_fbx:
        try:
            if args.split:
                objects,_ = read_scene(base)
            import naraka_fbx
            fbx = base.with_suffix('.fbx')
            result = naraka_fbx.export(objects,fbx,meta,info)
            info['FbxFile'] = fbx.name
            info['FbxCheck'] = result.get('Validation',{})
            notes.extend(result.get('Warnings',[]))
        except Exception as error:
            traceback.print_exc()
            notes.append('已保存工程，但附加 FBX 校验失败。'+str(error))
            for file in [base.with_suffix('.fbx'),base.with_suffix('.json')]:
                if file.exists():
                    file.rename(file.with_suffix(file.suffix+'.incomplete'))
    (args.output/'处理记录.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf8')
    print('NARAKA_OK',base.name,len(notes))


if __name__=='__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--input',required=True,type=Path)
    cli.add_argument('--output',required=True,type=Path)
    cli.add_argument('--level',type=int,choices=(0,1,2),default=0)
    cli.add_argument('--area',choices=('both','arms','feet'),default='both')
    cli.add_argument('--companion',action='append',default=[],type=Path)
    cli.add_argument('--no-fbx',action='store_true')
    cli.add_argument('--split',action='store_true')
    cli.add_argument('--channels',action='store_true')
    generate(cli.parse_args(sys.argv[sys.argv.index('--')+1:]))

