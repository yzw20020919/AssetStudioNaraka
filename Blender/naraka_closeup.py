"""Adaptive, interpolating subdivision for skinned triangular character meshes.

Keep the old control cage and use PN-style edge midpoints. Subdivide a
shared edge once, including at selection boundaries. UVs and split normals
are sampled per corner, skin weights per point. No welds, no global shrink.
"""
from collections import defaultdict
import math
import re

import bpy
import numpy as np


def _unit(x):
    return x / np.maximum(np.linalg.norm(x, axis=-1, keepdims=True), 1.e-16)


def _read(seq, field, width, dtype=np.float32):
    values = np.empty(len(seq) * width, dtype=dtype)
    seq.foreach_get(field, values)
    return values.reshape(-1, width)


def _select(ob, xyz, area):
    rig = ob.find_armature()
    if not rig:
        return None
    origin = {b.name: np.asarray(rig.matrix_world @ b.head_local) for b in rig.data.bones}
    rx = re.compile(r'foot|ankle|toe|脚|踝|足', re.I)
    hands = re.compile(r'(upper.?arm|fore.?arm|lower.?arm|hand|wrist|clavicle|shoulder|袖|腕|臂)', re.I)
    feet = [p for n, p in origin.items() if rx.search(n)]
    head = [p for n, p in origin.items() if n.lower().endswith(('head','头'))]
    height = max((np.linalg.norm(f-h) for f in feet for h in head), default=0)
    height = height if height > 1.e-5 else max(np.ptp(xyz, axis=0).max(), 1.e-5)
    # The foot itself can be entirely influenced by the calf near a boot.
    # Only extend the calf selection within the ankle, never to a skirt.
    zones = {}
    for g in ob.vertex_groups:
        if g.name not in origin:
            continue
        if area != 'arms' and rx.search(g.name):
            zones[g.index] = 1
        elif area != 'arms' and re.search('calf|shin|lower.?leg|小腿', g.name, re.I):
            zones[g.index] = 2
        elif area != 'feet' and hands.search(g.name):
            zones[g.index] = 3
    if not zones:
        return None
    near = np.zeros(len(xyz), bool)
    for f in feet:
        near |= np.linalg.norm(xyz - f, axis=1) <= height * .108
    selected = np.fromiter((sum(g.weight for g in v.groups if g.group in zones and
                            (zones[g.group] != 2 or near[v.index])) > .08
                            for v in ob.data.vertices), bool, count=len(xyz))
    if not selected.any():
        return None
    return selected, height


class _Piece:
    def __init__(self, ob, xyz, selection):
        self.ob = ob
        me = ob.data
        self.selected, self.unit = selection
        self.xyz = xyz
        self.faces = _read(me.loops, 'vertex_index', 1, np.int32).reshape(-1, 3)
        self.corners = _read(me.corner_normals, 'vector', 3).reshape(-1, 3, 3).astype(float)
        mtx = np.asarray(ob.matrix_world, float)[:3,:3]
        self.corners = _unit(self.corners @ np.linalg.inv(mtx))
        self.uvs = {l.name: _read(l.data, 'uv', 2).reshape(-1,3,2) for l in me.uv_layers}
        self.material = _read(me.polygons,'material_index',1,np.int32).ravel()
        self.smooth = np.array([p.use_smooth for p in me.polygons])
        self.edges = {tuple(sorted(e.vertices)): (e.use_edge_sharp, e.use_seam)
                      for e in me.edges if e.use_edge_sharp or e.use_seam}
        self.initial = len(xyz)
        self.weig = [{g.group:g.weight for g in v.groups} for v in me.vertices]
        self.iterations = []

    def mesh(self):
        ob = self.ob
        old = ob.data
        new = bpy.data.meshes.new(old.name + ' · 近景')
        inv = np.asarray(ob.matrix_world.inverted(),float)
        pts = self.xyz @ inv[:3,:3].T + inv[:3,3]
        new.from_pydata(pts.tolist(), [], self.faces.tolist())
        for m in old.materials:
            new.materials.append(m)
        new.polygons.foreach_set('material_index',np.ascontiguousarray(self.material, dtype=np.int32))
        new.polygons.foreach_set('use_smooth',np.ascontiguousarray(self.smooth, dtype=bool))
        for name, values in self.uvs.items():
            uv = new.uv_layers.new(name=name,do_init=False)
            uv.data.foreach_set('uv',np.ascontiguousarray(values,dtype=np.float32).ravel())
        if old.uv_layers:
            new.uv_layers.active_index = old.uv_layers.active_index
            for l in old.uv_layers:
                if l.active_render:
                    new.uv_layers[l.name].active_render = True
        for e in new.edges:
            flags = self.edges.get(tuple(sorted(e.vertices)))
            if flags:
                e.use_edge_sharp,e.use_seam = flags
        new.update()
        local = _unit(self.corners @ np.asarray(ob.matrix_world,float)[:3,:3])
        new.normals_split_custom_set(local.reshape(-1,3).tolist())
        # Build group data on a detached object. Swap only when all checks pass.
        tmp = bpy.data.objects.new('_NarakaPreview',new)
        try:
            for g in ob.vertex_groups:
                vg = tmp.vertex_groups.new(name=g.name)
                vg.lock_weight = g.lock_weight
            groups = list(tmp.vertex_groups)
            for j,row in enumerate(self.weig):
                for index,w in row.items():
                    if w > 0:
                        groups[index].add([j],w,'REPLACE')
            if new.validate(verbose=False,clean_customdata=False):
                raise ValueError(ob.name + ' 细分结果未通过网格校验')
            if len(new.vertices) != len(self.xyz) or len(new.loops) != 3*len(self.faces):
                raise ValueError('细分后拓扑数目不一致')
            if not np.isfinite(pts).all():
                raise ValueError('细分产生了非有限坐标')
            for key in old.keys():
                new[key] = old[key]
            return new
        finally:
            bpy.data.objects.remove(tmp,do_unlink=True)


def _layout(piece, step, keys, fixed):
    f=piece.faces
    ab=np.stack((f, np.roll(f,-1,axis=1)),axis=2).reshape(-1,2)
    edges, refs=np.unique(np.sort(ab,axis=1),axis=0,return_inverse=True)
    refs=refs.ravel()
    a,b=edges.T
    delta=piece.xyz[b]-piece.xyz[a]
    length=np.linalg.norm(delta,axis=1)
    # All incident faces share an edge decision. Avoid submillimetre filigree.
    on=(piece.selected[a] | piece.selected[b]) & (length > piece.unit*(.0014/(2**step)))
    for u,v in edges[~on]:
        fixed.add(tuple(sorted((keys[u],keys[v]))))
    if not on.any():
        return None
    ids=np.flatnonzero(on)
    m=np.full(len(edges),-1,dtype=int)
    m[ids]=np.arange(len(ids))+len(piece.xyz)
    pairs=edges[ids]
    # Adjacent faces are sampled independently at UV splits and hard creases.
    cn=piece.corners
    ns=np.stack((cn,np.roll(cn,-1,axis=1)),axis=2).reshape(-1,2,3)
    vec=piece.xyz[ab[:,1]]-piece.xyz[ab[:,0]]
    dot=(vec[:,None,:]*ns).sum(-1)
    bend=(dot[:,1,None]*ns[:,1]-dot[:,0,None]*ns[:,0])*.125
    nums=np.bincount(refs)
    mid=np.zeros((len(edges),3))
    np.add.at(mid,refs,bend)
    mid/=nums[:,None]
    idx=m[refs].reshape(-1,3)
    return pairs,idx,mid[ids],nums[ids],length[ids]


# Local corner numbers 0..2 are original, 3..5 are the midpoints of
# edges 01,12,20. Each template retains the input winding.
_PATTERNS={
    0:((0,1,2),),
    1:((0,3,2),(3,1,2)),
    2:((1,4,0),(4,2,0)),
    4:((2,5,1),(5,0,1)),
    3:((3,1,4),(0,3,4),(0,4,2)),
    6:((4,2,5),(1,4,5),(1,5,0)),
    5:((5,0,3),(2,5,3),(2,3,1)),
    7:((0,3,5),(3,1,4),(5,4,2),(3,4,5)),
}


def _triangulate(piece, idx):
    codes=(idx>=0) @ np.array([1,2,4])
    face_ids, corners=[],[]
    for mask, pat in _PATTERNS.items():
        src=np.flatnonzero(codes==mask)
        if src.size:
            face_ids.append(np.repeat(src,len(pat)))
            corners.append(np.tile(pat,(len(src),1)))
    src=np.concatenate(face_ids)
    lut=np.concatenate(corners)
    def sample(x):
        mid=(x+np.roll(x,-1,axis=1))*.5
        return np.concatenate((x,mid),axis=1)[src[:,None],lut]
    links=np.concatenate((piece.faces,idx),axis=1)[src[:,None],lut]
    normals=_unit(sample(piece.corners))
    uvs={name:sample(uv) for name,uv in piece.uvs.items()}
    return src,links,normals,uvs


def _step(parts, step, fixed):
    # Different objects can share a physical seam. Average edge displacements
    # by rest position only, keeping distinct UVs, vertex indices and groups.
    jobs=[]
    coords={}
    shared=defaultdict(list)
    border=defaultdict(set)
    for piece in parts:
        keys=[tuple(row) for row in np.rint(piece.xyz / piece.tolerance).astype(np.int64)]
        entry=_layout(piece,step,keys,fixed)
        if entry is None:
            continue
        pairs,idx,offset,counts,sizes=entry
        for i,(a,b) in enumerate(pairs):
            p,q=keys[a],keys[b]
            coords[p]=piece.xyz[a]
            coords[q]=piece.xyz[b]
            shared[tuple(sorted((p,q)))].append((offset,i,int(counts[i])))
        src,links,cn,uvs=_triangulate(piece,idx)
        centers=piece.xyz[pairs].mean(1)
        jobs.append((piece,pairs,offset,src,links,cn,uvs,centers))
    for (p,q),items in shared.items():
        if (p,q) in fixed:
            continue
        if len(items)==1 and items[0][2]==1:
            border[p].add(q)
            border[q].add(p)
    for (p,q),items in shared.items():
        if (p,q) in fixed:
            # An unselected copy still spans this edge. Both halves and
            # their descendants must stay on the same straight segment.
            center=tuple(np.rint((coords[p]+coords[q])/(2*parts[0].tolerance)).astype(np.int64))
            fixed.add(tuple(sorted((p,center))))
            fixed.add(tuple(sorted((center,q))))
            for row,i,_ in items:
                row[i]=0
            continue
        v=coords[q]-coords[p]
        length=math.sqrt(v@v)
        d=items[0][0][items[0][1]].copy()
        if len(items)>1:
            d=np.mean([arr[i] for arr,i,_ in items],axis=0)
        if len(items)==1 and items[0][2]==1 and len(border[p])==len(border[q])==2:
            # Shape the actual garment outline in its tangent plane too;
            # averaging lighting normals alone leaves polygonal cutouts.
            prev=coords[p]-coords[next(k for k in border[p] if k!=q)]
            nxt=coords[next(k for k in border[q] if k!=p)]-coords[q]
            pl=math.sqrt(prev@prev)
            nl=math.sqrt(nxt@nxt)
            if min(pl,nl,length)>1.e-10:
                u,w,t=prev/pl,nxt/nl,v/length
                if u@t>.58 and w@t>.58:
                    d=(u*length/(pl+length)-w*length/(nl+length))*length*.125
                    d-=t*(d@t)
        size=math.sqrt(d@d)
        if size>length*.105:
            d*=length*.105/size
        for row,i,_ in items:
            row[i]=d
    # Thin triangles cannot tolerate the same deflection as a broad surface.
    # Inhibit a dangerous edge on all copies of a seam, including adjacent faces.
    owner={(id(arr),i):items for items in shared.values() for arr,i,_ in items}
    for _ in range(8):
        changed=False
        for part,pairs,offset,src,links,_,_,centers in jobs:
            def cross(x):
                return np.cross(x[:,1]-x[:,0],x[:,2]-x[:,0])
            orig=cross(part.xyz[part.faces])[src]
            newer=cross(np.vstack((part.xyz,centers+offset))[links])
            bad=(orig*newer).sum(1) < (orig*orig).sum(1)*.045
            if bad.any():
                changed=True
                for edge in np.unique(links[bad])-len(part.xyz):
                    if edge>=0:
                        for row,i,_ in owner[id(offset),edge]:
                            row[i]=0
        if not changed:
            break
    else:
        raise ValueError('局部细分检测到翻转面，已保留原模型')
    for part,pairs,offset,src,links,cn,uvs,centers in jobs:
        start=len(part.xyz)
        for j,(a,b) in enumerate(pairs):
            va,vb=part.weig[a],part.weig[b]
            weights={k:(va.get(k,0.)+vb.get(k,0.))*.5 for k in va.keys() | vb.keys()}
            part.weig.append(weights)
            flags=part.edges.pop((a,b),None)
            if flags:
                part.edges[a,start+j]=part.edges[b,start+j]=flags
        part.xyz=np.vstack((part.xyz,centers+offset))
        part.faces=links
        part.selected=np.r_[part.selected,part.selected[pairs].any(1)]
        part.material=part.material[src]
        part.smooth=part.smooth[src]
        part.corners=cn
        part.uvs=uvs
        shifts=np.linalg.norm(offset,axis=1)
        part.iterations.append(dict(added=len(pairs),rounded=int((shifts>1.e-7).sum()),
                                   maxOffset=float(shifts.max())))


def refine(objects, levels=1, area='both'):
    if levels not in (0,1,2) or area not in ('both','arms','feet'):
        raise ValueError('无效的近景细分设置')
    report={'levels':levels,'area':area,'meshes':[],'warnings':[]}
    if not levels:
        return report
    bpy.context.view_layer.update()
    parts=[]
    for ob in objects:
        if ob.type!='MESH' or ob.hide_render or ob.get('naraka_closeup') or ob.get('naraka_fx') or ob.get('naraka_billboards'):
            continue
        if re.search(r'(^fx_|billboard|hair|scalp|eyelash|眉睫|双眼|头发)',ob.name,re.I):
            continue
        me=ob.data
        if len(me.polygons)<8 or not len(ob.vertex_groups):
            continue
        mat=np.asarray(ob.matrix_world,dtype=float)
        xyz=_read(me.vertices,'co',3) @ mat[:3,:3].T + mat[:3,3]
        select=_select(ob,xyz,area)
        if select is None:
            continue
        supported={'position','custom_normal','sharp_edge','sharp_face','material_index','uv_seam',
                   'UVMap'} | {l.name for l in me.uv_layers}
        extra=[attr.name for attr in me.attributes if not attr.name.startswith('.') and attr.name not in supported]
        reason=''
        if me.shape_keys or extra or any(s.link=='OBJECT' for s in ob.material_slots):
            reason='含形态键、独立材质或额外属性'
        elif any(len(p.vertices)!=3 for p in me.polygons) or any(e.is_loose for e in me.edges):
            reason='含非三角面或独立边'
        elif abs(np.linalg.det(mat[:3,:3]))<1.e-14:
            reason='变换矩阵不可逆'
        if reason:
            report['warnings'].append(f'{ob.name} {reason}，保留原网格')
            continue
        parts.append(_Piece(ob,xyz,select))
    if not parts:
        report['warnings'].append('未找到可安全细分的足部或手臂蒙皮网格')
        return report
    # Check both sides of unwelded seams, even if one side was skipped.
    tolerance = min(p.unit for p in parts)*1.e-6
    active = {p.ob for p in parts}
    fixed = set()
    for ob in objects:
        if ob in active or ob.type!='MESH' or ob.hide_render or ob.find_armature() is None:
            continue
        mat = np.asarray(ob.matrix_world,dtype=float)
        xyz = _read(ob.data.vertices,'co',3) @ mat[:3,:3].T + mat[:3,3]
        keys = [tuple(row) for row in np.rint(xyz/tolerance).astype(np.int64)]
        fixed.update(tuple(sorted((keys[a], keys[b]))) for a,b in _read(ob.data.edges,'vertices',2,np.int32))
    for part in parts:
        part.tolerance=tolerance
    for step in range(levels):
        _step(parts,step,fixed)
    ready=[(part,part.mesh()) for part in parts if part.iterations]
    for part,new in ready:
        obj=part.ob
        before=obj.data
        orig_groups=[g.name for g in obj.vertex_groups]
        obj.data=new
        if [g.name for g in obj.vertex_groups]!=orig_groups:
            obj.data=before
            raise ValueError(obj.name+' 顶点组不匹配')
        obj['naraka_closeup']=levels
        report['meshes'].append({'name':obj.name,'sourceVertices':part.initial,
                                 'vertices':len(new.vertices),'triangles':len(new.polygons),
                                 'passes':part.iterations})
        if before.users==0:
            bpy.data.meshes.remove(before)
    bpy.context.view_layer.update()
    return report

