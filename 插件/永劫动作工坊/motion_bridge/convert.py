"""Read-only conversion stage. Tracks are not applied until the complete plan passes validation."""
import json
import math
import zlib
from pathlib import Path
from collections import Counter
from mathutils import Vector, Quaternion, Matrix, Euler
from .rig import (bones_for, path_table, orientation, xyzq, muscle_plan,
                  evaluate_terms, ALIASES, qaxis)
from .reader import read_clip, _unique

FORMAT='MotionBridge.Map/1'

def load_map(path):
    if not path: return {}
    f=Path(path)
    if not f.is_file() or f.stat().st_size>4*1024*1024:
        raise ValueError('映射配置未找到或超过 4 MiB')
    data=json.loads(f.read_text(encoding='utf-8-sig'),object_pairs_hook=_unique)
    if not isinstance(data,dict) or data.get('schema')!=FORMAT:
        raise ValueError('请选择 MotionBridge.Map/1 格式的映射文件')
    for k in ('bones','paths','face','angles'):
        if not isinstance(data.get(k,{}),dict): raise ValueError('映射字段应为对象 '+k)
    return data

def meshes_for(scene,rig):
    return [m for m in scene.objects if m.type=='MESH' and
            (m.find_armature()==rig or m.parent==rig or any(x.type=='ARMATURE' and x.object==rig for x in m.modifiers))]

def shape_targets(scene,rig):
    table={}
    for m in meshes_for(scene,rig):
        keys=m.data.shape_keys
        if not keys: continue
        for k in list(keys.key_blocks)[1:]:
            table[(m.name,k.name)]=(keys,k)
    return table

def changing(values,eps=1e-6):
    a=values[0]
    return any(any(abs(x-y)>eps for x,y in zip(a,b)) for b in values[1:])

def face_id(t):
    return t['path']+'|'+t['attr'] if t['path'] not in ('','0') else t['attr']

def template(scene,rig,clips,cfg):
    bones=bones_for(rig,cfg)
    paths=path_table(rig)
    result={'schema':FORMAT,'bones':dict(bones),'paths':{},'face':{},'angles':{},
            'muscle_offset':42,'available_bones':[b.name for b in rig.pose.bones],
            'available_keys':[list(k) for k in shape_targets(scene,rig)],
            'unmatched_roles':[k for k in ALIASES if k not in bones]}
    for clip in clips:
        for t in clip['tracks']:
            if t['type']=='Transform':
                k=t['path']
                result['paths'][k]={'bone':paths.get(k) or ''}
            elif t['type'] in ('MonoBehaviour','Float','SkinnedMeshRenderer') and not t['attr'].startswith(('MotionT.','MotionQ.')):
                result['face'][face_id(t)]={'bone':'','axis':'X','degrees':0.0}
    for name in ('bones','paths','face','angles'):
        result[name].update(cfg.get(name,{}))
    result['muscle_offset']=cfg.get('muscle_offset',42)
    return result

def num(v,limit=10000):
    if type(v) not in (float,int) or not math.isfinite(v) or abs(v)>limit:
        raise ValueError('配置数值超出范围')
    return float(v)

def continuous(values):
    out=[]
    for q in values:
        q=q.normalized()
        if out and q.dot(out[-1])<0: q.negate()
        out.append(q)
    return out

class Plan:
    def __init__(self,scene,rig,opts,cfg):
        self.rig=rig
        self.scene=scene
        self.opts=opts
        self.cfg=cfg
        self.bones=bones_for(rig,cfg)
        self.lookup=path_table(rig)
        self.shapes=shape_targets(scene,rig)
        self.axes=orientation(rig,self.bones)
        self.tracks={}
        self.origins={}
        self.log=[]
        self.counts=Counter()
        self.missing=[]
        self.inputs=[]
        self.failed=[]
        self.offset=int(cfg.get('muscle_offset',42))
        if self.offset<14 or self.offset>1000: raise ValueError('无效的人形参数偏移')
        self.dynamic=set()
        self.rest_corrected=set()
        self.covered=set()

    def insert(self,target,prop,values,source,replace=False):
        # Targets are pose bones or (Key data, KeyBlock) tuples.
        shape=isinstance(target,tuple)
        k=(target[0],target[1].path_from_id('value')) if shape else (self.rig,target.path_from_id(prop))
        if k in self.tracks and not replace:
            self.log.append('同一目标已写入，忽略重复来源 '+source+' → '+k[1])
            return
        if not values or len(values)!=len(self.frames): raise ValueError('采样与时间长度不同')
        if any(not math.isfinite(c) or abs(c)>1e6 for v in values for c in v):
            raise ValueError('采样超出有效范围 '+k[1])
        ad=k[0].animation_data
        if ad and any(f.data_path==k[1] and not f.mute for f in ad.drivers):
            self.log.append('保留已有驱动，跳过 '+k[1]);return
        chan='形态键' if shape else target.name
        self.tracks[k]=(self.frames,values,chan)
        self.origins[k]=source
        if changing(values): self.dynamic.add(k)
        else: self.dynamic.discard(k)

    def rotate(self,name,qs,source,replace=False):
        p=self.rig.pose.bones[name]
        base=p.matrix_basis.to_quaternion()
        if not self.opts.get('preserve',True): base=Quaternion()
        if abs(base.w)<.999999: self.rest_corrected.add(name)
        qs=continuous([base @ q for q in qs])
        if p.rotation_mode=='QUATERNION':
            self.insert(p,'rotation_quaternion',[tuple(q) for q in qs],source,replace)
        elif p.rotation_mode=='AXIS_ANGLE':
            self.insert(p,'rotation_axis_angle',[(q.angle,*q.axis) for q in qs],source,replace)
        else:
            values=[]
            for q in qs:
                e=q.to_euler(p.rotation_mode,prev) if values else q.to_euler(p.rotation_mode)
                values.append(tuple(e));prev=e
            self.insert(p,'rotation_euler',values,source,replace)

    def human(self,clip):
        tracks={int(t['attr']):t['values'] for t in clip['tracks'] if t['type']=='Animator'
                and t['attr'].isdigit() and t['path'] in ('0','') and t['prop']=='value'}
        for t in clip['tracks']:
            if t['type']!='Float': continue
            for key,at in [('MotionT.',0),('MotionQ.',3)]:
                if t['attr'].startswith(key) and t['attr'][-1] in 'xyzw':
                    tracks.setdefault(at+'xyzw'.index(t['attr'][-1]),t['values'])
        if not tracks: return
        n=len(self.frames)
        muscles={i-self.offset:v for i,v in tracks.items() if self.offset<=i<self.offset+95}
        if muscles and not self.opts.get('approx',True):
            self.log.append('已关闭人形近似，跳过肌肉轨道')
            return
        if muscles and not {'Hips','Spine'}.issubset(self.bones):
            self.log.append('人形骨骼不完整，缺少 Hips 或 Spine，请配置骨骼映射')
            return
        if muscles:
            self.log.append('近似人形重定向，使用目标静置方向与可调角度，未使用原 Avatar。')
            self.counts['肌肉参数']+=len(muscles)
            for role,bone,pre,post,plan in muscle_plan(self.rig,self.bones,self.cfg,self.opts.get('fingers',True)):
                ids={x[0] for x in plan}&muscles.keys()
                if not ids: continue
                self.covered.update(ids)
                self.rotate(bone,[pre @ evaluate_terms(plan,muscles,i,self.cfg.get('angles',{})) @ post
                                  for i in range(n)],'肌肉 '+role)
            self.log.append('匹配肌肉参数 %d / %d'%(len(self.covered),len(muscles)))
        if any(i>=self.offset+95 for i in tracks):
            self.log.append('跳过未标定的附加位移通道，保留目标比例')
        if any(i in tracks for i in range(14,self.offset)): self.log.append('未套用脚手 IK 目标轨道')
        left,up,front,height=self.axes
        C=Matrix((-left,up,front)).transposed()
        def group(start,size):
            if not all(j in tracks for j in range(start,start+size)): return None
            return [tuple(tracks[j][i][0] for j in range(start,start+size)) for i in range(n)]
        def basis(q):
            return (C @ xyzq(q).to_matrix() @ C.transposed()).to_quaternion()
        root_motion=self.opts.get('root',False)
        hips=self.bones.get('Hips')
        root=self.bones.get('Root') or hips
        # Motion and body coordinates can already contain the same displacement.
        # Write horizontal movement once, on the carrier. Keep relative body lift.
        t=group(0,3); q=group(3,4); h=group(7,3); r=group(10,4)
        if root_motion and root and t:
            p=self.rig.pose.bones[root]
            B=p.bone.matrix_local.to_quaternion().inverted()
            factor=self.opts.get('scale',1.)/max(.00001,abs(self.rig.matrix_world.to_scale().z))
            self.insert(p,'location',[tuple(p.location+B @ (C @ (Vector(v)-Vector(t[0])))*factor) for v in t],'根位移')
        if hips and h and (not root_motion or hips!=root or not t):
            p=self.rig.pose.bones[hips]; B=p.bone.matrix_local.to_quaternion().inverted()
            seq=[]
            for i,v in enumerate(h):
                offset=Vector(v)-Vector(h[0])
                if t: offset-=(Vector(t[i])-Vector(t[0]))/max(.01,height)
                if not root_motion or t: offset.x=offset.z=0
                seq.append(tuple(p.location+B @ (C @ offset)*height*self.opts.get('scale',1.)))
            self.insert(p,'location',seq,'重心起伏')
        if root_motion and root and q and (root!=hips or not r):
            B=self.rig.data.bones[root].matrix_local.to_quaternion()
            first=basis(q[0]).inverted()
            self.rotate(root,[B.inverted() @ (first @ basis(v)) @ B for v in q],'根旋转')
        if hips and r:
            B=self.rig.data.bones[hips].matrix_local.to_quaternion()
            series=[]
            for i,v in enumerate(r):
                delta=basis(v)
                if q and (not root_motion or root!=hips): delta=basis(q[i]).inverted() @ delta
                series.append(B.inverted() @ delta @ B)
            self.rotate(hips,series,'重心旋转')

    def transform(self,clip):
        paths=self.cfg.get('paths',{})
        names={str(zlib.crc32(t['path'].encode('utf8'))):t['path'] for t in clip['tracks']
               if t['type']=='Transform' and t['path'] and not t['path'].isdigit()}
        for t in sorted(clip['tracks'],key=lambda t:t['index']<0):
            if t['type']!='Transform' or t['prop']=='value': continue
            key=t['path']
            label=names.get(key,key)
            item=paths.get(key,paths.get(label,{}))
            if isinstance(item,str): item={'bone':item}
            name=item.get('bone',self.lookup.get(key) or self.lookup.get(label))
            if not name and key and not key.isdecimal() and key not in paths:
                leaf=key.rsplit('/',1)[-1]
                if leaf in self.rig.pose.bones: name=leaf
            if not name or name not in self.rig.pose.bones:
                if changing(t['values']): self.missing.append('路径 '+label)
                continue
            if name==self.bones.get('Root') and not self.opts.get('root',False): continue
            p=self.rig.pose.bones[name]
            source='变换 '+key
            values=t['values']
            if not changing(values) and not any(k.startswith('rest_') for k in item): continue
            space=item.get('space','UNITY')
            if space not in ('UNITY','LOCAL'): raise ValueError('变换空间需为 UNITY 或 LOCAL')
            C=Matrix.Diagonal(Vector((-1.,1.,1.))) if space=='UNITY' else Matrix.Identity(3)
            if item.get('basis_xyzw'): C=xyzq(item['basis_xyzw']).to_matrix() @ C
            prop=t['prop']
            if prop in ('rotation','euler'):
                quats=[xyzq(v) if prop=='rotation' else Euler(tuple(math.radians(x) for x in v),'ZXY').to_quaternion() for v in values]
                rest=xyzq(item['rest_xyzw']) if 'rest_xyzw' in item else quats[0]
                if 'rest_xyzw' not in item: self.counts['首帧相对旋转']+=1
                rel=[(C @ (rest.inverted() @ q).to_matrix() @ C.transposed()).to_quaternion() for q in quats]
                self.rotate(name,rel,source)
            elif prop=='location':
                if p.bone.use_connect:
                    self.counts['跳过相连骨位移']+=1;continue
                origin=Vector(item.get('rest_pos',values[0]))
                factor=num(item.get('scale',1.))*self.opts.get('scale',1.)
                self.insert(p,'location',[tuple(p.location+C @ (Vector(v)-origin)*factor) for v in values],source)
            elif prop=='scale' and self.opts.get('scales',False):
                rest=item.get('rest_scale',values[0])
                if min(abs(x) for x in rest)<.0001: raise ValueError('静置缩放含零值 '+name)
                self.insert(p,'scale',[tuple(p.scale[j]*v[j]/rest[j] for j in range(3)) for v in values],source)
            self.counts['变换匹配']+=1

    def face(self,clip,as_layer):
        cfg=self.cfg.get('face',{})
        rotations={}
        keys={}
        for t in clip['tracks']:
            if t['prop']!='value' or t['type'] in ('Animator','Unbound'): continue
            attr=t['attr']
            if attr.startswith(('MotionT.','MotionQ.')): continue
            ident=face_id(t)
            spec=cfg.get(ident,cfg.get(attr))
            if spec is None and attr.startswith('blendShape.'):
                spec={'key':attr[len('blendShape.'):],'gain':.01}
            if spec is None or not (spec.get('bone') or spec.get('key')):
                if changing(t['values']): self.missing.append('表情 '+ident)
                continue
            gain=num(spec.get('gain',1.))
            bias=num(spec.get('offset',0.))
            vals=[v[0]*gain+bias for v in t['values']]
            if spec.get('key'):
                found=[v for (mesh,k),v in self.shapes.items() if k==spec['key'] and
                       (not spec.get('mesh') or mesh==spec['mesh'])]
                if len(found)!=1:
                    self.missing.append('形态键不唯一或缺失 '+ident);continue
                owner,k=found[0]
                if k in keys: raise ValueError('形态键重复映射 '+k.name)
                seq=[(max(k.slider_min,min(k.slider_max,f)),) for f in vals]
                if not changing(seq): continue
                keys[k]=True
                self.insert((owner,k),'value',seq,'形态键 '+ident)
            else:
                bone=spec['bone']
                if bone not in self.rig.pose.bones:
                    self.missing.append('面骨 '+bone);continue
                axis=spec.get('axis','X')
                if axis not in ('X','Y','Z'): raise ValueError('面骨轴只能选 X、Y、Z')
                deg=num(spec.get('degrees',0.),180.)
                if deg==0: self.missing.append('未设角度 '+ident);continue
                accum=rotations.setdefault(bone,[Quaternion() for _ in vals])
                for i,v in enumerate(vals): accum[i]=accum[i] @ qaxis(axis,max(-180.,min(180.,v*deg)))
            self.counts['表情关联']+=1
        for bone,qs in rotations.items():
            if changing([tuple(q) for q in qs]):
                self.rotate(bone,qs,'面骨 '+bone,replace=as_layer)

    def add(self,clip,as_layer=False):
        scene=self.scene
        fps=scene.render.fps/scene.render.fps_base
        start=self.opts.get('start',1); speed=self.opts.get('speed',1.)
        self.frames=[start+x*fps/speed for x in clip['times']]
        if self.frames[-1]>1048574 or any(b-a<1e-5 for a,b in zip(self.frames,self.frames[1:])):
            raise ValueError('帧范围或时间间隔超出可用精度')
        self.inputs.append(clip['name'])
        self.log.append('%s   %.3f 秒   %.3g Hz   %d 个采样时刻'%(clip['name'],clip['duration'],clip['fps'],len(self.frames)))
        self.log.extend(clip['warnings'])
        before=dict(self.tracks)
        if not as_layer: self.human(clip)
        self.transform(clip)
        self.face(clip,as_layer)
        if not any(self.tracks[k] is not before.get(k) for k in self.dynamic):
            self.failed.append(clip['name']+' 未匹配到可运动的目标。请核对骨架、路径或表情映射。')

    @property
    def moving_bones(self):
        return {self.tracks[k][2] for k in self.dynamic if k[0]==self.rig}

    def summary(self):
        return '变化骨骼 %d，形态键 %d，未匹配 %d'%(len(self.moving_bones),sum(k[0]!=self.rig for k in self.dynamic),len(set(self.missing)))

    def report(self):
        notes=[self.summary(), '目标骨架  '+self.rig.name+'   识别 %d 根语义骨骼'%len(self.bones)]
        notes+=self.log+[f'{k}  {v}' for k,v in self.counts.items()]
        if self.rest_corrected: notes.append('保留原姿态旋转 %d 根'%len(self.rest_corrected))
        if self.moving_bones=={self.bones.get('Root')}: notes.append('只有根运动，无四肢姿态变化')
        notes+=self.failed+['','运动目标']+[self.origins[k]+' → '+k[0].name+' / '+k[1] for k in self.dynamic]
        notes+=['','未关联的变化通道']+sorted(set(self.missing))
        notes+=['','已识别骨骼']+[k+' → '+v for k,v in self.bones.items()]
        return '\n'.join(notes)

def build(scene,rig,opts,cfg,clips):
    if not clips: raise ValueError('请选择工作台的动画 JSON 或配对 BIN')
    plan=Plan(scene,rig,opts,cfg)
    for i,c in enumerate(clips):
        plan.add(c,as_layer=(i==1))
    if len(clips)>1 and abs(clips[0]['duration']-clips[1]['duration'])>.001:
        plan.log.append('两段时长不同，按各自原始时长对齐起点')
    if plan.moving_bones=={plan.bones.get('Root')} and not opts.get('root',False):
        plan.failed.append('只有根运动，请核对骨骼或开启根运动')
    return plan

