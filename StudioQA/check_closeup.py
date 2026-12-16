"""Blender background QA. Pass -- original.blend refined.blend [report.json]."""
import bpy
import json
import numpy as np
import sys
from pathlib import Path
from mathutils import Matrix
import math

def edges(obj):
    mesh=obj.data
    return [tuple(e.vertices) for e in mesh.edges]

def data(ob):
    p=np.empty(3*len(ob.data.vertices),dtype='f')
    ob.data.vertices.foreach_get('co',p)
    g=[x.name for x in ob.vertex_groups]
    w=[{g[k.group]:k.weight for k in v.groups if k.weight>0} for v in ob.data.vertices]
    return p.reshape(-1,3),w

def sample(path):
    bpy.ops.wm.open_mainfile(filepath=str(path),use_scripts=False,load_ui=False)
    bpy.context.view_layer.update()
    return {o.name:o for o in bpy.context.scene.objects if o.type=='MESH'}

def test():
    args=sys.argv[sys.argv.index('--')+1:]
    orig=sample(args[0])
    ref={n:data(m) for n,m in orig.items()}
    oldtris=sum(len(o.data.polygons) for o in orig.values())
    result=sample(args[1])
    assert result.keys()==ref.keys()
    stats={'before':oldtris,'after':0,'vertices':0,'originals':0,'maxWeightDelta':0,'maxPositionDelta':0,'changed':[]}
    for k,ob in result.items():
        p,w=data(ob)
        pos,wt=ref[k]
        n=len(pos)
        assert np.isfinite(p).all()
        assert len(p)>=n and ob.find_armature()
        assert all(abs(sum(row.values())-1)<1.e-4 for row in w)
        val=float(np.linalg.norm(pos-p[:n],axis=1).max())
        delta=max((abs(a.get(key,0)-b.get(key,0)) for a,b in zip(wt,w) for key in a.keys()|b.keys()),default=0.)
        assert val<.000001 and delta<.000001
        stats['maxWeightDelta']=max(delta,stats['maxWeightDelta'])
        stats['maxPositionDelta']=max(val,stats['maxPositionDelta'])
        if n<len(p):
            stats['changed'].append(k)
            assert min(f.area for f in ob.data.polygons)>0
        stats['after']+=len(ob.data.polygons)
        stats['vertices']+=len(p)
        stats['originals']+=n
    assert all(im.packed_file and im.size[0]>0 for im in bpy.data.images if im.users and im.source=='FILE')
    assert not bpy.data.libraries
    rig=next(o for o in bpy.context.scene.objects if o.type=='ARMATURE')
    stats['bones']=len(rig.data.bones)
    def capture():
        deps=bpy.context.evaluated_depsgraph_get()
        return {name:np.array([tuple(v.co) for v in ob.evaluated_get(deps).data.vertices])
                for name,ob in result.items() if ob.get('naraka_closeup')}
    init=capture()
    for part in ('gMan R Foot','gMan L Forearm','gMan R UpperArm'):
        b=rig.pose.bones[part]
        m=b.matrix_basis.copy()
        b.matrix_basis=m@Matrix.Rotation(math.radians(15),4,'X')
        bpy.context.view_layer.update()
        diff={key:float(np.linalg.norm(x-init[key],axis=1).max()) for key,x in capture().items()}
        assert max(diff.values())>0.001
        stats[part]=[k for k,d in diff.items() if d>1.e-4]
        b.matrix_basis=m
        bpy.context.view_layer.update()
    stats['maxResetError']=max(float(np.linalg.norm(x-init[k],axis=1).max()) for k,x in capture().items())
    assert stats['maxResetError']<1.e-5
    print(json.dumps(stats,ensure_ascii=False,indent=2))
    if len(args)>2:
        Path(args[2]).write_text(json.dumps(stats,ensure_ascii=False,indent=2),encoding='utf-8')
test()

