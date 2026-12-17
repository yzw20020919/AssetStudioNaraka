"""Portable wardrobe data, original channels and verified mesh-by-mesh deliveries."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import struct
import tempfile
import zlib

import bpy
import numpy as np
import naraka_materials as nm
import naraka_fbx as fb


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')


def clean(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name)[:64].rstrip('. ')


def _wardrobe_rules():
    # Use only the application's own definitions. Do not register the add-on
    # or load code from an input scene, reference, or the export directory.
    root = Path(__file__).resolve().parents[1]
    script = root/'插件'/'naraka_wardrobe.py'
    if not script.exists() and root.name == 'NarakaAssetDesk':
        script = root.parent/'永劫衣装洗练'/'naraka_wardrobe.py'
    spec = importlib.util.spec_from_file_location('_naraka_wardrobe_rules', script)
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    return rules


def _previous(rules, path, code, notes):
    """Prefer edited sidecars only when the ID matches this exact garment."""
    disk = path.with_name('wardrobe.json')
    text = bpy.data.texts.get('wardrobe.json')
    for source, exists in (('外置',disk.is_file()), ('内嵌',text is not None)):
        if not exists:
            continue
        try:
            if source == '外置':
                if disk.is_symlink() or disk.stat().st_size > rules.V3_SIZE:
                    raise ValueError('请使用 2 MB 以内的本地文件')
                raw = disk.read_text('utf-8-sig')
            else:
                raw = text.as_string()
                if len(raw.encode('utf8')) > rules.V3_SIZE:
                    raise ValueError('配置超过 2 MB')
            doc = json.loads(raw, object_pairs_hook=rules._v3_nodup)
            if not isinstance(doc,dict) or doc.get('asset') != code:
                raise ValueError('资源编号不符')
            if doc.get('schema') == rules.V3_SCHEMA:
                rules.v3_validate(doc,code)
            elif doc.get('schema') != 'Naraka.WardrobeProfile/2' or not isinstance(doc.get('materials'),dict):
                raise ValueError('配置版本或材质表无效')
            return doc
        except (OSError,ValueError,TypeError,RecursionError,OverflowError) as exc:
            notes.append(source+' wardrobe.json 未采用，保留原文件 · '+str(exc))
    return None


def _prepare_masks(rules, folders, path, meshes, meta, notes):
    """Pack source masks independently from the previews in the model FBX."""
    slots = {m['Name'].casefold():m.get('Slots') or [] for m in meta.get('FbxMaterials', [])}
    images, seen = {}, set()
    for ob in meshes:
        if ob.get('naraka_fx') or ob.get('naraka_lod') or ob.name.lower().startswith('fx_'):
            continue
        for source in ob.material_slots:
            mat = source.material and rules.origin(source.material)
            if not mat or not mat.node_tree or mat in seen:
                continue
            seen.add(mat)
            kind = rules.native_kind(mat)
            if kind in rules.MASKS:
                suffix, uv, _ = rules.MASKS[kind]
                try:
                    if not ob.data.uv_layers.get(uv):
                        raise ValueError('缺少 '+uv)
                    image = rules.mask_image(suffix, folders)
                    if not image or not image.packed_file or not image.size[0]:
                        raise ValueError('未能内嵌 '+suffix)
                except (OSError,RuntimeError,ValueError) as exc:
                    notes.append(rules.slot_label(mat,kind)+' 洗练遮罩不完整 '+str(exc))
            if kind or mat.node_tree.nodes.get('分区R') or not slots or rules._gen_samplers(mat):
                continue
            key = rules._gen_source(mat).casefold()
            matches = [s for s in slots.get(key,[]) if re.search(r'_pm\.png$',s.get('File') or '',re.I)]
            if not matches or not rules._gen_clothing(mat,ob,selected=True):
                continue
            if len(matches) > 1:
                notes.append(mat.name+' 匹配到多个 PM 贴图，请手动确认分区。')
                continue
            try:
                slot = matches[0]
                image = nm._load_image(path.parent,slot,False,images)
                uv = ob.data.uv_layers.active
                if not uv:
                    raise ValueError('缺少 UV')
                tex = nm._texture(mat.node_tree,image,slot,'PM · 分区候选',-1850,950,uv.name)
                tex.name = 'NR_WardrobeMask'
            except (OSError, ValueError, RuntimeError) as exc:
                notes.append(mat.name+' 分区图未载入 '+str(exc))


def profile(objects, path, meta, out, notes, companions=()):
    rules = _wardrobe_rules()
    folders = [path.parent]
    if path.suffix.lower() == '.blend':
        folders.append(path.parent.parent)
    folders.extend(Path(c).resolve().parent for c in companions)
    source = (meta.get('Source', {}).get('Name', '') if meta.get('Schema')=='NarakaAssetDesk.Model/1' else '')
    code = source.removesuffix('.fbx') or rules.v3_asset(objects) or path.stem
    rigs = [ob for ob in objects if ob.type=='ARMATURE']
    if len(rigs)>1:
        rigs = [ob for ob in rigs if rules.v3_asset([ob]) == code]
        if len(rigs)!=1:
            raise ValueError('找不到唯一的衣装骨架')
    rig = rigs[0] if rigs else None
    meshes = [ob for ob in objects if ob.type=='MESH' and rules.owner(ob)==rig]
    if rig and not rig.get('naraka_asset'):
        rig['naraka_asset'] = code
    if not rig:
        notes.append('未发现衣装骨架，生成的洗练配置需要绑定骨架后使用。')
    previous = _previous(rules,path,code,notes)
    _prepare_masks(rules,folders,path,meshes,meta,notes)
    try:
        config = rules.v3_generate(meshes,code,previous)
        raw = rules._v3_encode(config)
    except (TypeError,ValueError,KeyError,RecursionError,OverflowError) as exc:
        if not previous:
            raise
        notes.append('旧洗练配置无法完整迁移，已保留原文件并重新生成 · '+str(exc))
        config = rules.v3_generate(meshes,code)
        raw = rules._v3_encode(config)
    if not config['materials']:
        notes.append('未检测到可确认的衣装材质，请在洗练面板选择衣装网格追加分区。')
    for name, item in config['materials'].items():
        if item.get('review'):
            notes.append(name+' · '+str(item['review']))
    (out/'wardrobe.json').write_text(raw, encoding='utf8')
    rules._v3_embed(raw)
    return len(config['materials'])


def png8(path, a):
    def chunk(name, data):
        return struct.pack('>I',len(data))+name+data+struct.pack('>I',zlib.crc32(name+data))
    h,w = a.shape
    rows = np.zeros((h,w+1),dtype=np.uint8)
    rows[:,1:] = a[::-1]
    path.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,0,0,0,0))+
                     chunk(b'IDAT',zlib.compress(rows.tobytes(),2))+chunk(b'IEND',b''))


def planes(path, entry):
    im = bpy.data.images.load(str(path),check_existing=False)
    try:
        im.colorspace_settings.name = 'Non-Color'
        im.alpha_mode = 'CHANNEL_PACKED'
        w,h = im.size
        if not w or not h or w*h>67108864 or im.channels!=4:
            raise ValueError('无法拆分或尺寸过大')
        data = np.empty(w*h*4,np.float32)
        im.pixels.foreach_get(data)
        data = np.rint(np.clip(data.reshape(h,w,4),0,1)*255).astype('uint8')
        entry.update(width=w,height=h,planes8={})
        for i,letter in enumerate('RGBA'):
            name = path.stem+'_'+letter+'.png'
            png8(path.with_name(name),data[:,:,i])
            entry['planes8'][letter]=name
    finally:
        bpy.data.images.remove(im)


def channels(path, meta, out, notes):
    folder = out/'原始通道'
    folder.mkdir()
    rows = []
    def add(name, content, role, uses):
        dest = folder/(f'{len(rows)+1:03d}_'+clean(Path(name).stem)+Path(name).suffix[:10])
        dest.write_bytes(content)
        item = dict(name=name,file=dest.name,role=role,materials=uses,sha256=hashlib.sha256(content).hexdigest())
        rows.append(item)
        if dest.suffix.lower() in {'.png','.tga','.jpg','.jpeg','.tif','.tiff'}:
            try:
                planes(dest,item)
            except Exception as exc:
                notes.append(name+' 已保留原件，拆分失败 '+str(exc))
    if meta.get('FbxTextureFiles'):
        for row in meta['FbxTextureFiles']:
            name = row['File']
            src = (path.parent/name).resolve()
            if src.parent!=path.parent or src.name!=name or not src.is_file():
                notes.append('未读取贴图 '+name)
                continue
            uses = [m['Name'] for m in meta['FbxMaterials'] if any(s.get('File')==name for s in m['Slots'])]
            add(name,src.read_bytes(),row.get('Role'),uses)
        dump(folder/'材质引用.json',{k:meta.get(k) for k in ('Source','FbxMaterials','FbxTextureFiles','UnityDependencies')})
    else:
        for im in list(bpy.data.images):
            if not im.users or not im.packed_file:
                continue
            refs = [m.name for m in bpy.data.materials if m.node_tree and any(
                n.type=='TEX_IMAGE' and n.image==im for n in m.node_tree.nodes)]
            add(Path(im.filepath).name or im.name, im.packed_file.data, im.colorspace_settings.name,refs)
    dump(folder/'channels.json',rows)
    return len(rows)


def pieces(objects, out, meta, notes):
    """Stage all parts before readback resets the scene. Share cached texture conversions."""
    if not bpy.app.background:
        raise RuntimeError("分件导出与回读仅可在独立后台执行。")
    folder = out/'分件FBX'
    folder.mkdir()
    rows, jobs, mats, images = [], [], {}, {}
    meshes = [o for o in objects if o.type=='MESH' and not o.hide_render and
              not (o.get('naraka_lod') or o.get('naraka_fx') or o.name.lower().startswith('fx_'))]
    # FBX import order varies across runs. Keep file numbers stable for a given set.
    meshes.sort(key=lambda o: (o.name.casefold(), o.name))
    if not meshes:
        notes.append('无可见分件')
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        for i,ob in enumerate(meshes,1):
            name = ob.name
            path = folder/(f'{i:03d}_'+clean(name)+'.fbx')
            row = dict(name=name)
            rows.append(row)
            try:
                rig = ob.find_armature()
                rigs = {rig.name:set(rig.data.bones.keys())} if rig else {}
                data = dict(Schema='NarakaAssetDesk.BlenderReadback/1',FbxFile=path.name,
                    Source=meta.get('Source'),SourceFbxSha256=meta.get('FbxSha256'),
                    SourceBlendSha256=meta.get('BlendSha256'),Processing={'Part':name},
                    Images=[],Meshes=[],Armatures=[],Actions=[],Warnings=[],
                    OriginalMaterials=[s.name for s in ob.material_slots],ReadbackBlender=bpy.app.version_string)
                original = {name:fb._capture(ob)}
                used = set()
                for slot in ob.material_slots:
                    mat = slot.material
                    if mat not in mats:
                        mats[mat]=fb._portable(mat,Path(tmp),images,data['Warnings'])
                    slot.link='OBJECT'
                    slot.material=mats[mat]
                    if slot.material and slot.material.node_tree:
                        used.update(n.image for n in slot.material.node_tree.nodes if n.type=='TEX_IMAGE')
                data['Images']=[r for img,r in images.values() if img in used]
                stage=Path(tmp)/f'{i}.fbx'
                fb._stage(stage,[ob],[rig] if rig else [])
                jobs.append((row,stage,path,data,original,rigs))
            except Exception as exc:
                row['error']=str(exc)
        for row,stage,path,data,original,rigs in jobs:
            try:
                fb._validate(stage,data,original,rigs)
                data['FbxSha256']=hashlib.sha256(stage.read_bytes()).hexdigest()
                doc=stage.with_suffix('.json')
                dump(doc,data)
                stage.rename(path)
                try:
                    doc.rename(path.with_suffix('.json'))
                except OSError:
                    path.rename(stage)
                    raise
                row.update(file=path.name,sha256=data['FbxSha256'],validation=data['Validation'],
                           rig=next(iter(rigs),None))
                notes.extend(w for w in data['Warnings'] if w not in notes)
            except Exception as exc:
                row['error']=str(exc)
    dump(folder/'分件清单.json',rows)
    failed=sum('error' in r for r in rows)
    if failed:notes.append(f'{failed} 件回读未通过，详见分件清单。')
    return {'ok':len(rows)-failed,'failed':failed}

