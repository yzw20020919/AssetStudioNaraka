"""Create fresh Actions on the directly addressed targets only. Never edit old F-curves."""
import json
import math
import uuid
import bpy

def snapshot(scene,plan):
    if scene.motion_bridge.last:
        raise ValueError('已保留一份导入前状态。请先恢复或确认保留上次动作')
    entries=[]
    owners={}
    for owner,path in plan.tracks:
        if owner not in owners:
            if not owner.is_editable: raise ValueError('目标为只读数据 '+owner.name)
            ad=owner.animation_data
            if ad and ad.use_tweak_mode: raise ValueError('请先退出 NLA 调整模式')
            prev=ad.action if ad else None
            entry=dict(name=owner.name,key=owner!=plan.rig,had=bool(ad),
                       old=prev.name if prev else '',slot=ad.action_slot_handle if prev else 0,
                       nla=ad.use_nla if ad else True,
                       influence=ad.action_influence if ad else 1.,
                       blend=ad.action_blend_type if ad else 'REPLACE',
                       fake=bool(prev and prev.use_fake_user),props={})
            owners[owner]=entry
            entries.append(entry)
        v=owner.path_resolve(path)
        owners[owner]['props'][path]=v if isinstance(v,float) else list(v)
    return dict(token=uuid.uuid4().hex,rig=plan.rig.name,pose=plan.rig.data.pose_position,
                start=scene.frame_start,end=scene.frame_end,frame=scene.frame_current,
                sub=scene.frame_subframe,preview=scene.use_preview_range,entries=entries)

def resolve(e):
    owner=(bpy.data.shape_keys if e['key'] else bpy.data.objects).get(e['name'])
    if not owner: raise ValueError('找不到导入时的目标 '+e['name'])
    return owner

def restore(scene,state=None,rollback=False):
    state=state or json.loads(scene.motion_bridge.last)
    rig=bpy.data.objects.get(state['rig'])
    if not rig or rig.type!='ARMATURE': raise ValueError('原骨架已更名或删除')
    pairs=[(e,resolve(e)) for e in state['entries']]
    if not rollback:
        for e,owner in pairs:
            ad=owner.animation_data
            if not ad or not ad.action or ad.action.get('mb_session')!=state['token']:
                raise ValueError('当前动作已切换。为保留手动修改，请切回导入动作或选择保留当前状态')
            if e['old'] and not bpy.data.actions.get(e['old']):
                raise ValueError('原动作已更名或删除')
            for path in e['props']: owner.path_resolve(path)
    restore_fake={}
    for e,owner in pairs:
        ad=owner.animation_data
        if not ad: continue
        old=bpy.data.actions.get(e['old'])
        if rollback and not e.get('touched'): continue
        ad.action=old
        if old:
            slot=next((s for s in old.slots if s.handle==e['slot']),None)
            if slot: ad.action_slot=slot
            if old.is_editable: restore_fake[old]=e['fake']
        ad.use_nla=e['nla']; ad.action_influence=e['influence']; ad.action_blend_type=e['blend']
        for path,values in e['props'].items():
            obj,prop=path.rsplit('.',1)
            setattr(owner.path_resolve(obj),prop,values)
        if not e['had'] and not ad.drivers and not ad.nla_tracks:
            owner.animation_data_clear()
    for action,fake in restore_fake.items(): action.use_fake_user=fake
    rig.data.pose_position=state['pose']
    scene.frame_start=state['start'];scene.frame_end=state['end']
    scene.use_preview_range=state['preview']
    scene.frame_set(state['frame'],subframe=state['sub'])
    scene.motion_bridge.last=''

def _check_playback(scene,plan):
    # Choose actual changes, including a peak when both endpoints are identical.
    choices=set()
    for owner,path in plan.dynamic:
        times,values,name=plan.tracks[(owner,path)]
        choices.add(times[0]); choices.add(times[-1])
        if len(choices)<14:
            i=max(range(len(values)),key=lambda j:sum((a-b)**2 for a,b in zip(values[0],values[j])))
            choices.add(times[i])
    first={}
    moved=set()
    for time in sorted(choices):
        f=math.floor(time)
        scene.frame_set(f,subframe=time-f)
        for owner,path in plan.dynamic:
            name=plan.tracks[(owner,path)][2]
            if owner==plan.rig:
                key=('B',name)
                val=tuple(v for row in owner.pose.bones[name].matrix for v in row)
            else:
                key=('K',owner.name,path)
                val=(owner.path_resolve(path),)
            old=first.setdefault(key,val)
            if any(abs(a-b)>1e-6 for a,b in zip(old,val)): moved.add(key)
    if not moved: raise ValueError('曲线未产生实际姿态或形态变化，已回滚。请检查约束、驱动及骨架')
    body=plan.moving_bones-{plan.bones.get('Root')}
    if body and not any(k[0]=='B' and k[1] in body for k in moved):
        raise ValueError('未观察到目标骨骼姿态变化，已回滚。请检查控制器和约束')
    return len(moved)

def apply(scene,plan):
    if plan.failed or not plan.dynamic:
        raise ValueError('没有可应用的完整映射，请先查看检查报告')
    state=snapshot(scene,plan)
    created=[]
    try:
        if any(k[0]==plan.rig for k in plan.tracks): plan.rig.data.pose_position='POSE'
        for e in state['entries']:
            owner=resolve(e)
            ad=owner.animation_data_create()
            old=ad.action
            e['touched']=True
            if old and old.is_editable: old.use_fake_user=True
            act=bpy.data.actions.new(('MB.Face.' if e['key'] else 'MB.Pose.')+plan.inputs[0])
            created.append(act)
            act['mb_session']=state['token']
            act['mb_inputs']=' / '.join(plan.inputs)
            act['mb_summary']=plan.summary()
            act.use_fake_user=True
            ad.use_nla=False;ad.action=act;ad.action_influence=1.;ad.action_blend_type='REPLACE'
            for path in e['props']:
                times,values,_=plan.tracks[(owner,path)]
                for i,channel in enumerate(zip(*values)):
                    fc=act.fcurve_ensure_for_datablock(owner,path,index=i)
                    fc.keyframe_points.add(len(times))
                    coords=[z for pair in zip(times,channel) for z in pair]
                    fc.keyframe_points.foreach_set('co',coords)
                    for pt in fc.keyframe_points: pt.interpolation='LINEAR'
                    fc.update()
                    if plan.opts.get('loop') and len(times)>1: fc.modifiers.new('CYCLES')
            act.use_cyclic=bool(plan.opts.get('loop'))
            owner.update_tag()
        start=min(t[0][0] for t in plan.tracks.values())
        end=max(t[0][-1] for t in plan.tracks.values())
        scene.use_preview_range=False
        scene.frame_start=round(start)
        scene.frame_end=max(scene.frame_start+1,math.ceil(end-1e-4))
        moved=_check_playback(scene,plan)
        scene.frame_set(scene.frame_start)
        scene.motion_bridge.last=json.dumps(state,ensure_ascii=False)
        return '生成 %d 个 Action，抽检到 %d 个目标变化，帧段 %d–%d'%(len(created),moved,scene.frame_start,scene.frame_end)
    except Exception:
        restore(scene,state,True)
        for a in created:
            a.use_fake_user=False
            if not a.users: bpy.data.actions.remove(a)
        raise

