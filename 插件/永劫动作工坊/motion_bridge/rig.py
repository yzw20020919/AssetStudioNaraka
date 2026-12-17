"""Rest-space mapping for humanoid armatures. No scene mutation."""
import re
import zlib
import math
from mathutils import Quaternion, Vector, Matrix

def norm(s):
    s = s.casefold().split(':')[-1]
    return re.sub(r'[^a-z0-9]', '', s).removeprefix('mixamorig')

def aliases():
    result = {
        'Root': ['MotionRoot', 'Root', 'Genesis2Female'],
        'Hips': ['gMan Pelvis', 'hip', 'pelvis', 'hips'],
        'Spine': ['gMan Spine', 'abdomen', 'spine', 'spine_01'],
        'Chest': ['gMan Spine1', 'abdomen2', 'spine1', 'spine_02', 'chest'],
        'UpperChest': ['gMan Spine2', 'spine2', 'spine_03', 'upperchest', 'chest'],
        'Neck': ['gMan Neck','neck','neck_01'], 'Head': ['gMan Head','head'],
        'Jaw': ['Face_M_Jaw','jaw','lowerJaw'],
    }
    for side, p in (('Left','L'), ('Right','R')):
        for role, game, daz, common in (
            ('Shoulder','Clavicle','Collar','clavicle'),
            ('UpperArm','UpperArm','Shldr','upper_arm'),
            ('LowerArm','Forearm','ForeArm','forearm'),
            ('Hand','Hand','Hand','hand'), ('UpperLeg','Thigh','Thigh','thigh'),
            ('LowerLeg','Calf','Shin','shin'), ('Foot','Foot','Foot','foot'),
            ('Toes','Toe0','Toe','toe'), ('Eye','Eye','Eye','eye')):
            ls=['gMan '+p+' '+game, p.lower()+daz, side+role, common+'.'+p, side+game, game+'_'+p]
            if role=='UpperArm': ls.append(side+'Arm')
            if role=='UpperLeg': ls.append(side+'UpLeg')
            if role=='LowerLeg': ls.append(side+'Leg')
            if role=='Toes': ls.append(side+'ToeBase')
            if role=='Eye': ls.insert(0,'Face_'+p+'_Yanqiu')
            result[side+role]=ls
        for j,f in enumerate(('Thumb','Index','Middle','Ring','Little')):
            for k in range(3):
                digit=f if j!=4 else 'Pinky'
                result[side+f+str(k+1)]=[
                    'gMan '+p+' Finger'+str(j)+(str(k) if k else ''),
                    p.lower()+digit+str(k+1),side+'Hand'+digit+str(k+1),side+f+str(k+1)]
    return result

ALIASES=aliases()

def bones_for(rig, cfg):
    byname={}
    for b in rig.data.bones:
        byname.setdefault(norm(b.name),[]).append(b.name)
    out={}
    for key,name in cfg.get('bones',{}).items():
        if not name: continue
        if key not in ALIASES or name not in rig.pose.bones:
            raise ValueError('无效骨骼映射 '+str(key)+' → '+str(name))
        if name in out.values(): raise ValueError('重复使用同一目标骨骼 '+name)
        out[key]=name
    for key,options in ALIASES.items():
        if key in cfg.get('bones',{}): continue
        for candidate in options:
            hits=byname.get(norm(candidate),[])
            if len(hits)==1 and hits[0] not in out.values():
                out[key]=hits[0]
                break
    return out

def path_table(rig):
    paths={}
    for b in rig.data.bones:
        name=b.name
        for parent in [None]+list(b.parent_recursive):
            if parent: name=parent.name+'/'+name
            for key in (name,str(zlib.crc32(name.encode('utf8')))):
                if key not in paths: paths[key]=b.name
                if paths[key]!=b.name: paths[key]=None
    return paths

def xyzq(v):
    if len(v)!=4: raise ValueError('四元数需要 xyzw 四个值')
    q=Quaternion((v[3],v[0],v[1],v[2]))
    if q.magnitude<1e-8: raise ValueError('无效零四元数')
    return q.normalized()

def orientation(rig,bones):
    def at(key):
        return rig.data.bones[bones[key]].head_local.copy()
    up=None
    for top in ('Head','Neck','UpperChest','Chest','Spine'):
        if top in bones and 'Hips' in bones:
            up=at(top)-at('Hips')
            if up.length>1e-5: break
    if up is None or up.length<1e-5: up=rig.matrix_world.to_quaternion().inverted() @ Vector((0,0,1))
    up.normalize()
    left=None
    for role in ('UpperArm','UpperLeg','Shoulder','Hand'):
        if 'Left'+role in bones and 'Right'+role in bones:
            left=at('Left'+role)-at('Right'+role)
            if left.length>1e-5: break
    if left is None or left.length<1e-5: left=rig.matrix_world.to_quaternion().inverted() @ Vector((1,0,0))
    front=left.cross(up).normalized()
    if front.length<.9: raise ValueError('无法区分骨架的上方和左右方向，请校正映射')
    left=up.cross(front).normalized()
    height=1.0
    if 'Hips' in bones:
        ends=[at(k).dot(up) for k in ('LeftFoot','RightFoot','LeftToes','RightToes') if k in bones]
        if ends: height=max(.001,at('Hips').dot(up)-min(ends))
    return left,up,front,height

def qaxis(axis,deg):
    if isinstance(axis,str):
        axis={'X':(1,0,0),'Y':(0,1,0),'Z':(0,0,1)}[axis]
    return Quaternion(axis,math.radians(deg))

def muscle_plan(rig,bones,cfg,with_fingers):
    """Return rotations as functions of the standardized 95 normalized controls.
    Degree ranges here are editable approximations, not an Avatar solver.
    Convert an A-pose and a T-pose through the same neutral armature frame.
    """
    left,up,front,height=orientation(rig,bones)
    plan=[]
    adj={}
    for side,s in [('Left',1),('Right',-1)]:
        for chain,target in [(('UpperArm','LowerArm','Hand'),left*s),(('UpperLeg','LowerLeg','Foot'),-up)]:
            for a,b in zip(chain,chain[1:]):
                if side+a in bones and side+b in bones:
                    vec=rig.data.bones[bones[side+b]].head_local-rig.data.bones[bones[side+a]].head_local
                    if vec.length>1e-5: adj[side+a]=vec.rotation_difference(target)
            if chain[-1]=='Hand': adj[side+'Hand']=adj.get(side+'LowerArm',Quaternion())
    def add(role,parent,items):
        if role not in bones: return
        B=rig.data.bones[bones[role]].matrix_local.to_quaternion()
        pre=B.inverted() @ adj.get(parent,Quaternion()).inverted()
        post=adj.get(role,Quaternion()) @ B
        plan.append((role,bones[role],pre,post,items))
    # Each term consists of index, signed rotation axis, negative/positive angle, angle at zero.
    def term(i,axis,lo,hi=None,zero=0):
        return i,axis,lo,hi if hi is not None else -lo,zero
    for k,role in enumerate(('Spine','Chest','UpperChest','Neck','Head')):
        bend,tilt,twist=((30,25,30),(25,20,25),(15,15,20),(35,30,40),(40,30,50))[k]
        i=k*3
        part=[term(i,left,-bend),term(i+1,front,tilt),term(i+2,up,-twist)]
        if role=='Chest' and 'UpperChest' not in bones:
            part.extend([term(6,left,-15),term(7,front,15),term(8,up,-20)])
        add(role,None,part)
    for j,(side,s) in enumerate((('Left',1),('Right',-1))):
        out=left*s
        leg=21+j*8
        arm=37+j*9
        add(side+'UpperLeg',None,[
            term(leg,-left,115,-45),term(leg+1,(-up).cross(out),-35,55),term(leg+2,up*s,-50,50)])
        add(side+'LowerLeg',side+'UpperLeg',[
            term(leg+3,left,145,0,72.5),term(leg+4,up*s,-30,30)])
        add(side+'Foot',side+'LowerLeg',[term(leg+5,-left,45,-50),term(leg+6,up*s,-30,30)])
        add(side+'Toes',None,[term(leg+7,-left,40,-35)])
        add(side+'Shoulder',None,[term(arm,out.cross(up),-15,30),term(arm+1,out.cross(front),25,-15)])
        add(side+'UpperArm',None,[term(arm+2,out.cross(up),-85,90),term(arm+3,out.cross(front),90,-45),term(arm+4,-left,-90,90)])
        add(side+'LowerArm',side+'UpperArm',[term(arm+5,out.cross(front),145,0,72.5),term(arm+6,-left,-90,90)])
        add(side+'Hand',side+'LowerArm',[term(arm+7,out.cross(up),-70,70),term(arm+8,out.cross(front),30,-30)])
        add(side+'Eye',None,[term(15+j*2,-left,-20,20),term(16+j*2,up*s,-30,30)])
        if with_fingers:
            for f,digit in enumerate(('Thumb','Index','Middle','Ring','Little')):
                start=55+20*j+4*f
                for d in range(3):
                    idx=start+(0,2,3)[d]
                    curl=50 if f==0 else (80,90,65)[d]
                    terms=[term(idx,out.cross(-up),curl,0,curl*.5)]
                    if not d: terms.append(term(start+1,out.cross(front),-15,15))
                    key=side+digit+str(d+1)
                    adj[key]=adj.get(side+'Hand',Quaternion())
                    add(key,side+'Hand',terms)
    add('Jaw',None,[term(19,left,22,0,5),term(20,up,-8,8)])
    return plan

def evaluate_terms(plan,samples,idx,overrides):
    result=Quaternion()
    for n,axis,lo,hi,zero in plan:
        if n not in samples: continue
        v=max(-1.,min(1.,samples[n][idx][0]))
        limit=overrides.get(str(n))
        if limit is not None:
            lo,zero,hi=map(float,limit)
            if not all(abs(x)<=360 for x in (lo,zero,hi)): raise ValueError('肌肉角度范围异常')
        angle=zero+(hi-zero)*v if v>=0 else zero+(lo-zero)*(-v)
        result=result @ qaxis(axis,angle)
    return result.normalized()

