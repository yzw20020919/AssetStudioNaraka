"""Batch generation, reversible per-face masking and preview selection."""
import json, uuid, math, hashlib
import bpy
import numpy as np
from mathutils.kdtree import KDTree
from .scan import Surface,normalize,array,resolve_image,field_for,detect
from .mask import apply_mask,remove_mask

def pack(d):
    return json.dumps(d,ensure_ascii=False,separators=(',',':'),default=lambda x:x.item())

def fingerprint(o,slot):
    m=o.data
    h=hashlib.blake2b(digest_size=16)
    for seq,key,n,d in [(m.vertices,'co',3,'f'),(m.loops,'vertex_index',1,'i'),(m.polygons,'material_index',1,'i'),(m.polygons,'loop_start',1,'i')]:
        h.update(array(seq,key,n,d))
    for t in m.uv_layers:
        h.update(t.name.encode());h.update(array(t.data,'uv',2))
    h.update(str([v.name for v in o.vertex_groups]).encode())
    h.update(str(tuple(round(v,5) for v in o.matrix_world.to_scale())).encode())
    return h.hexdigest()

def preview_of(ob):
    if ob is None:return
    if '_pg_preview' in ob:return ob
    return next((c for c in ob.children if '_pg_preview' in c),None)

def last_of(ob):
    if ob is None:return
    src=ob.parent if ob.get('_pg_batch') else ob
    if not src:return
    return max((c for c in src.children if c.get('_pg_batch')),key=lambda c:c.get('_pg_number',0),default=None)

def unique(raw,o,A,limit):
    if not raw:return []
    previous=[line for child in o.children if child.get('_pg_batch') for line in json.loads(child.get('_pg_taken','[]'))]
    coords=[a['co'] for a in raw]+[a[:3] for a in previous]
    vec=np.asarray(coords)@A.T
    sizes=[a['radius'] for a in raw]+[a[3] for a in previous]
    kd=KDTree(len(vec))
    for i,p in enumerate(vec):kd.insert(p,i)
    kd.balance()
    blocked=set();items=[]
    for i in sorted(range(len(raw)),key=lambda k:-raw[k].get('score',1)):
        if i in blocked:continue
        item=raw[i]
        nearby=[j for _,j,d in kd.find_range(vec[i],sizes[i]*.8) if i!=j and d<min(sizes[j],sizes[i])*.76]
        if any(j>=len(raw)for j in nearby):continue
        for j in nearby:
            if j in blocked:continue
            other=raw[j]
            if item.get('ratio') and np.linalg.norm(np.array(item['tex'][item['txidx']])-other['tex'][item['txidx']])<1.e-5:
                item['spots'][0]['faces']=sorted(set(item['spots'][0]['faces']+other['spots'][0]['faces']))
            else:item['spots']+=other['spots']
            # Start halfway between double-sided cards, preserving the skinned anchor.
            if np.dot(item['normal'],other['normal'])<-.8:
                item['co']=((np.array(item['co'])+other['co'])*.5).tolist()
                item['double']=True
            blocked.add(j)
        items.append(item);blocked.add(i)
        if len(items)>limit:raise ValueError('候选超过 %d 颗，请缩小选区或提高单批上限'%limit)
    return items

def analyze(o,cfg,selected=None,pairs=None):
    slot=o.active_material_index
    s=Surface(o,selected,slot)
    uv_name='';image=''
    if cfg.mode=='UV':
        if cfg.hi<cfg.lo:raise ValueError('最大半径必须大于等于最小半径')
        img,uv=resolve_image(o.active_material,cfg)
        if not img:raise ValueError('未找到贴图，请手动指定一张带圆点的贴图')
        uv_name=cfg.uv_name or uv or next((l.name for l in o.data.uv_layers if l.active_render),'')
        if uv_name not in s.names:raise ValueError('找不到 UV，请选择此物体的 UV 层')
        field=field_for(img,cfg.channel)
        dots=detect(field,cfg.threshold,cfg.lo,cfg.hi,cfg.roundness)
        raw=s.strip(uv_name,dots,*img.size,cfg)
        image=img.name
    elif cfg.mode=='LINE':
        unit=.001/bpy.context.scene.unit_settings.scale_length
        raw=s.line(pairs or [],cfg.step_mm*unit,cfg.diameter_mm*.5*unit)
    else:
        if cfg.mode=='PATCH' and selected is None:raise ValueError('按连片生成请先进入编辑模式选择珠片')
        raw=s.cards(cfg.mode=='PATCH')
    items=unique(raw,o,s.A,cfg.limit)
    if not items:raise ValueError('没有新增候选。检查选区、活动材质、贴图通道和半径范围')
    return dict(mode=cfg.mode,slot=slot,uv=uv_name,image=image,items=items,hash=fingerprint(o,slot),raw=len(raw))

def bead_grid(seg,rings):
    pts=[[0.,0.,1.]];faces=[]
    for t in range(1,rings):
        v=math.pi*t/rings
        for i in range(seg):
            a=math.tau*i/seg
            pts.append([math.sin(v)*math.cos(a),math.sin(v)*math.sin(a),math.cos(v)])
    bot=len(pts);pts.append([0.,0.,-1.])
    for i in range(seg):
        a=i+1;b=(i+1)%seg+1
        faces.append((0,a,b))
        for t in range(rings-2):
            faces.append((a,a+seg,b+seg,b));a+=seg;b+=seg
        faces.append((bot,b,a))
    return np.array(pts),faces

def material(tmp):
    key='_pg_marker' if tmp else '_pg_plain'
    mat=next((m for m in bpy.data.materials if m.get(key)),None)
    if not mat:
        mat=bpy.data.materials.new('珍珠 · 青色预览' if tmp else '珍珠 · 柔白')
        mat[key]=True;mat.use_nodes=True
        mat.diffuse_color=(.01,.94,.89,1.) if tmp else (.82,.74,.62,1.)
        bs=next(n for n in mat.node_tree.nodes if n.type=='BSDF_PRINCIPLED')
        bs.inputs['Base Color'].default_value=mat.diffuse_color
        bs.inputs['Roughness'].default_value=.21
        if tmp:
            bs.inputs['Emission Color'].default_value=mat.diffuse_color
            bs.inputs['Emission Strength'].default_value=.7
    return mat

def skin(src,obj,items,n):
    groups=[obj.vertex_groups.new(name=v.name) for v in src.vertex_groups]
    unbound=0
    bones={b.name for mod in src.modifiers if mod.type=='ARMATURE' and mod.object for b in mod.object.data.bones if b.use_deform}
    for k,item in enumerate(items):
        ws={}
        for i,w in zip(item['vs'],item['mix']):
            for g in src.data.vertices[i].groups:
                if g.group<len(groups):ws[g.group]=ws.get(g.group,0.)+g.weight*w
        total=sum(w for j,w in ws.items() if groups[j].name in bones)
        if bones and total<=1.e-8:unbound+=1
        ids=list(range(k*n,(k+1)*n))
        for j,w in ws.items():
            if w>1.e-9:groups[j].add(ids,min(1.,w/total if total>1.e-8 and groups[j].name in bones else w),'REPLACE')
    for mod in src.modifiers:
        if mod.type!='ARMATURE':continue
        m=obj.modifiers.new(mod.name,mod.type)
        for key in ('object','use_deform_preserve_volume','use_multi_modifier','use_vertex_groups','use_bone_envelopes','vertex_group','invert_vertex_group','show_render','show_viewport','show_in_editmode'):
            setattr(m,key,getattr(mod,key))
    obj['_pg_unbound']=unbound

def remove(obj):
    m=obj.data
    bpy.data.objects.remove(obj,do_unlink=True)
    if not m.users:bpy.data.meshes.remove(m)

def focus(o):
    for ob in bpy.context.selected_objects:ob.select_set(False)
    o.select_set(True);bpy.context.view_layer.objects.active=o

def layout(src,items,cfg):
    A=np.array(src.matrix_world.to_3x3());inv=np.linalg.inv(A)
    centers=np.array([q['co'] for q in items]);r=np.array([q['radius'] for q in items])*cfg.scale
    N=normalize(np.array([q['normal'] for q in items])@inv)
    N[np.linalg.norm(N,axis=1)<.01]=(0.,0.,1.)
    U=normalize(np.cross(np.eye(3)[np.argmin(abs(N),axis=1)],N))
    V=np.cross(N,U)
    centers+=((r*np.array([0. if q.get('double') else cfg.lift for q in items]))[:,None]*N)@inv.T
    if cfg.spacing and len(items)>1:
        points=centers@A.T
        kd=KDTree(len(points))
        for i,p in enumerate(points):kd.insert(p,i)
        kd.balance();shrink=np.ones(len(points))
        for i,p in enumerate(points):
            for _,j,d in kd.find_range(p,2.05*r[i]):
                if i==j:continue
                k=.98*d/(r[i]+r[j])
                shrink[i]=min(k,shrink[i]);shrink[j]=min(k,shrink[j])
        r*=shrink
    return A,inv,centers,r,np.stack([U,V,N],axis=1)


def produce(src,batch,cfg,tmp=False):
    items=batch['items'];slot=batch['slot']
    A,inv,centers,rad,axes=layout(src,items,cfg)
    grid,faces=bead_grid(8,4) if tmp else bead_grid(cfg.segments,cfg.rings)
    n=len(grid);cnt=len(items)
    if n*cnt>1800000:raise ValueError('此批网格太密，请降低段数或分批处理')
    if np.linalg.det(A)<0:faces=[f[::-1] for f in faces]
    verts=centers[:,None,:]+(grid@axes@inv.T)*rad[:,None,None]
    name=('预览 · ' if tmp else '珍珠 · ')+src.name+' · '+str(cnt)
    m=bpy.data.meshes.new(name)
    ob=bpy.data.objects.new(name,m)
    try:
        def active_layers(layer):
            if layer.exclude or layer.hide_viewport or layer.collection.hide_viewport:return
            yield layer.collection
            for child in layer.children:yield from active_layers(child)
        visible=set(active_layers(bpy.context.view_layer.layer_collection))
        collection=next((c for c in src.users_collection if c in visible and c.is_editable),bpy.context.collection)
        collection.objects.link(ob);ob.parent=src
        m.from_pydata(verts.reshape(-1,3).tolist(),[],[tuple(i+k*n for i in f)for k in range(cnt)for f in faces])
        m.update()
        m.polygons.foreach_set('use_smooth',np.ones(len(m.polygons),dtype=bool))
        skin(src,ob,items,n)
        if tmp:
            m.materials.append(material(True));ob.color=(.03,1.,.9,1.);ob.show_in_front=cfg.xray
            ob.hide_render=True
            ix=m.attributes.new('_pg_index','INT','POINT')
            ix.data.foreach_set('value',np.repeat(np.arange(1,cnt+1,dtype='i'),n))
            ob['_pg_preview']=pack(batch);ob['_pg_size']=cnt;ob['_pg_mode']=batch['mode']
            for seq in (m.edges,m.polygons,m.vertices):seq.foreach_set('select',np.zeros(len(seq),dtype=bool))
        else:
            if cfg.original and slot<len(src.material_slots) and src.material_slots[slot].material:
                mat=src.material_slots[slot]
                m.materials.append(src.data.materials[slot] or mat.material)
                if mat.link=='OBJECT':
                    ob.material_slots[0].link='OBJECT';ob.material_slots[0].material=mat.material
            else:m.materials.append(material(False))
            idx=m.attributes.new('pearl_patch_id','INT','FACE')
            idx.data.foreach_set('value',np.repeat(np.arange(1,cnt+1,dtype='i'),len(faces)))
            vi=array(m.loops,'vertex_index',1,'i').ravel()
            # Preserve each layer, including secondary UVs sampled by dye masks.
            meta={}
            for j,q in enumerate(items):
                meta[j+1]=dict(center=centers[j].tolist(),radius=float(rad[j]),basis_x=(axes[j,0]@A).tolist(),basis_y=(axes[j,1]@A).tolist(),world_basis=True,uv_regions={},uv_mat={})
            for z,layer in enumerate(src.data.uv_layers):
                uv=m.uv_layers.new(name=layer.name,do_init=False)
                value=[]
                for j,q in enumerate(items):
                    c=np.array(q['tex'][z])
                    rot=np.eye(2)
                    if q.get('txidx')==z:
                        w,h=q['spots'][0]['width'],q['spots'][0]['height']
                        a=q['angle'];cs=math.cos(a);sn=math.sin(a)
                        rot=np.array([[cs,-sn*h/w],[sn*w/h,cs]])
                        spread=np.array(q['ratio'])
                    elif 'spans'in q:spread=np.asarray(q['spans'][z])
                    else:spread=np.array([.00035,.00035])
                    mat=rot@np.diag(spread)
                    meta[j+1]['uv_regions'][layer.name]=np.r_[c-spread,c+spread].tolist()
                    meta[j+1]['uv_mat'][layer.name]=mat.tolist()
                    value.append(c+cfg.uv_fraction*grid[:,:2]@mat.T)
                uv.data.foreach_set('uv',np.asarray(value,dtype='f').reshape(-1,2)[vi].ravel())
            if len(m.uv_layers):
                m.uv_layers.active_index=src.data.uv_layers.active_index
                for j,l in enumerate(src.data.uv_layers):
                    if l.active_render:m.uv_layers[j].active_render=True
            m['pearl_uv_data']=pack(meta)
            ob['_pg_taken']=pack([q['co']+[q['radius']] for q in items])
            ob['_pg_count']=cnt;ob['_pg_mode']=batch['mode']
        m.update()
        space=bpy.context.space_data
        if space and space.type=='VIEW_3D' and space.local_view:ob.local_view_set(space,True)
        return ob
    except Exception:
        remove(ob);raise

def prepare(o,cfg):
    if not o or o.type!='MESH' or o.get('_pg_preview') or o.get('_pg_batch') or not o.is_editable:raise ValueError('请选择可编辑的源网格')
    if preview_of(o):raise ValueError('请先确认或取消现有预览')
    if o.mode=='EDIT' and len(bpy.context.objects_in_mode)>1:raise ValueError('一次只编辑一个源物体')
    selected=pairs=None
    if o.mode=='EDIT':
        o.update_from_editmode()
        if cfg.mode=='LINE':
            sel=array(o.data.edges,'select',1,'?').ravel()
            pairs=array(o.data.edges,'vertices',2,'i')[sel].tolist()
        else:
            selected=array(o.data.polygons,'select',1,'?').ravel()
            if not selected.any():raise ValueError('请先选择珠链所在的面')
    elif cfg.mode=='LINE':raise ValueError('沿边排珠需要在编辑模式选择边')
    editing=o.mode=='EDIT'
    if editing:leave_edit()
    try:batch=analyze(o,cfg,selected,pairs)
    except Exception:
        if editing:bpy.ops.object.mode_set(mode='EDIT')
        raise
    ob=produce(o,batch,cfg,True);focus(ob)
    return ob

def markers(ob,action='ALL'):
    if not ob or not ob.parent or ob.parent.type!='MESH':raise ValueError('找不到预览对应的源物体')
    editing=ob.mode=='EDIT'
    if editing:leave_edit()
    batch=json.loads(ob['_pg_preview'])
    attr=ob.data.attributes.get('_pg_index')
    if not attr:raise ValueError('预览编号已损坏，请重新扫描')
    ids=array(attr.data,'value',1,'i').ravel()
    keep=set(ids)
    if action!='ALL':
        if not editing:raise ValueError('请在预览的编辑模式选择要处理的珠点')
        pick=set(ids[array(ob.data.vertices,'select',1,'?').ravel()])
        if not pick:raise ValueError('请先选择预览珠点')
        keep=keep-pick if action=='DROP' else pick
    batch['items']=[q for i,q in enumerate(batch['items'],1) if i in keep]
    if not batch['items']:raise ValueError('没有剩余珠点，可直接取消预览')
    return batch

def leave_edit():
    if bpy.context.mode=='EDIT_MESH':bpy.ops.object.mode_set(mode='OBJECT')

def update(ob,cfg,action):
    src=ob.parent
    batch=markers(ob,action)
    leave_edit()
    if batch['hash']!=fingerprint(src,batch['slot']):raise ValueError('源网格或 UV 已变化，请取消后重新识别')
    new=produce(src,batch,cfg,True)
    remove(ob);focus(new)
    return new

def commit(ob,cfg):
    batch=markers(ob);src=ob.parent
    leave_edit()
    if batch['hash']!=fingerprint(src,batch['slot']):raise ValueError('源网格或 UV 已变化，请取消后重新识别')
    n=batch['slot'];last=last_of(src)
    child=produce(src,batch,cfg)
    tag=uuid.uuid4().hex[:12]
    original=src.data
    try:
        child['_pg_batch']=tag;child['_pg_number']=1 if not last else last.get('_pg_number',0)+1
        if cfg.hide_old and batch['mode']!='LINE' and (not src.material_slots or n>=len(src.material_slots) or not src.material_slots[n].material):
            child['_pg_no_material']=True
        elif cfg.hide_old and batch['mode']!='LINE':
            spots=[dict(s,rx=s['rx']*cfg.erase,ry=s['ry']*cfg.erase)for q in batch['items']for s in q['spots']]
            if original.users>1 or not original.is_editable:src.data=original.copy()
            result=apply_mask(src,[n],batch['uv'],spots,tag)
            child['_pg_mask']=pack(result)
    except Exception:
        remove_mask(src,tag)
        if src.data!=original:
            copy=src.data;src.data=original
            if not copy.users:bpy.data.meshes.remove(copy)
        remove(child);raise
    remove(ob);focus(child)
    return child

def cancel(ob):
    src=ob.parent;leave_edit();remove(ob)
    if src:focus(src)

def revert(obj):
    latest=last_of(obj)
    if not latest:raise ValueError('没有可撤回的通用珍珠批次')
    if obj.get('_pg_batch') and latest!=obj:raise ValueError('请先撤回最近一批，或选源物体依次撤回')
    src=latest.parent;leave_edit()
    remove_mask(src,latest['_pg_batch'])
    remove(latest);focus(src)

