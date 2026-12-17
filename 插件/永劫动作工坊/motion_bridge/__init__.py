bl_info={
    "name":"永劫动作工坊 · Motion Bridge",
    "author":"Codex",
    "version":(1,0,0),
    "blender":(5,3,0),
    "location":"3D 视图 → N → 永劫动作",
    "description":"检查用户导出的 Animation/2，重定向身体与已映射的面部轨道，烘焙为 Action 或 FBX",
    "category":"Animation",
}
import json
import hashlib
from pathlib import Path
import bpy
from bpy.props import BoolProperty, StringProperty, FloatProperty, IntProperty, PointerProperty, EnumProperty, CollectionProperty
from . import convert, bake, fbx, rig as mapping
from .reader import read_clip

def local_list():
    path=Path(bpy.utils.user_resource('CONFIG'))/'motion_bridge_library.json'
    if not path.is_file() or path.stat().st_size>2*1024*1024: return []
    try:
        items=json.loads(path.read_text(encoding='utf-8-sig'))
        if isinstance(items,list) and all(isinstance(d,dict) and all(
                k in d for k in ('title','duration','status','path','sha256','clip')) for d in items):
            return items[:100]
    except (OSError,ValueError): pass
    return []

def absolute(path):
    return bpy.path.abspath(path.strip()) if path.strip() else ''

def target(context):
    s=context.scene.motion_bridge
    active=context.active_object
    rig=s.target
    if not rig and active: rig=active if active.type=='ARMATURE' else active.find_armature()
    if not rig:
        ar=[x for x in context.scene.objects if x.type=='ARMATURE']
        if len(ar)==1: rig=ar[0]
    if not rig or context.view_layer.objects.get(rig.name)!=rig or rig.type!='ARMATURE':
        raise ValueError('请选择当前场景的目标骨架或绑定的网格')
    return rig

def settings(context,optional=False):
    s=context.scene.motion_bridge
    rig=target(context)
    paths=[absolute(p) for p in (s.clip,s.face) if p.strip()]
    clips=[read_clip(p) for p in paths]
    if not optional and not clips: raise ValueError('请先选择 Animation/2 文件')
    if len(clips)>1 and clips[0]['name']==clips[1]['name']: raise ValueError('身体与面部选中了同一片段')
    cfg=convert.load_map(absolute(s.config))
    opts={k:getattr(s,k) for k in ['root','preserve','scales','fingers','approx','start','loop','speed','scale']}
    return s,rig,opts,cfg,clips

def record(s,message,report=''):
    s.status=message
    if not report: return
    text=bpy.data.texts.get(s.report) if s.report else None
    if not text or not text.get('motion_bridge_generated'):
        text=bpy.data.texts.new('永劫动作 · 检查报告.txt')
        text['motion_bridge_generated']=True
        s.report=text.name
    text.clear();text.write(report)
    text.cursor_set(0,character=0)

def run_plan(context,apply):
    s,rig,opts,cfg,clips=settings(context)
    if apply and context.mode not in ('OBJECT','POSE'): raise ValueError('请切换到物体模式或姿态模式')
    plan=convert.build(context.scene,rig,opts,cfg,clips)
    report=plan.report()
    s.channels.clear()
    for clip in clips:
        for t in clip['tracks']:
            if t['type'] not in ('Float','MonoBehaviour','SkinnedMeshRenderer') or t['attr'].startswith(('MotionT.','MotionQ.')): continue
            k=convert.face_id(t)
            if k not in s.channels and convert.changing(t['values']): s.channels.add().name=k
    if s.channel not in s.channels: s.channel=''
    msg=plan.summary()
    if plan.failed: msg='未完成映射。'+msg
    record(s,msg,report)
    if apply:
        msg=bake.apply(context.scene,plan)
        record(s,msg,msg+'\n'+report)
    return msg

class MB_Channel(bpy.types.PropertyGroup):
    name:StringProperty()

class MB_OT_pick(bpy.types.Operator):
    bl_idname='motion_bridge.pick'
    bl_label='选择本机片段'
    item:IntProperty(min=0)

    def execute(self,context):
        try:
            s=context.scene.motion_bridge
            row=local_list()[self.item]
            path=Path(row['path'])
            if not path.is_file() or path.stat().st_size>128*1024*1024 or hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:
                raise ValueError('片段路径或内容已改变，请在下方手动选择新文件')
            if row['clip'].endswith('_facial') and s.clip:
                s.face=str(path)
            else:
                s.clip=str(path);s.face=''
            s.status=str(row['title'])+'   '+row['status']+'。请点检查映射'
            return {'FINISHED'}
        except Exception as ex:
            self.report({'ERROR'},str(ex))
            return {'CANCELLED'}

class MB_MT_local(bpy.types.Menu):
    bl_idname='MB_MT_local'
    bl_label='本机片段'
    def draw(self,context):
        layout=self.layout
        items=local_list()
        if not items: layout.label(text='尚无本地清单，请直接选择 JSON 或 BIN')
        last=''
        for i,row in enumerate(items):
            mode=row['status'].split(' · ')[0]
            if mode!=last:
                layout.separator()
                layout.label(text=mode)
                last=mode
            layout.operator('motion_bridge.pick',text=f"{row['title']}   {row['duration']} 秒").item=i

class MB_Settings(bpy.types.PropertyGroup):
    target:PointerProperty(type=bpy.types.Object,name="骨架",poll=lambda self,x:x.type=='ARMATURE')
    clip:StringProperty(name="身体或单段",subtype='FILE_PATH')
    face:StringProperty(name="叠加面部",subtype='FILE_PATH')
    config:StringProperty(name="映射配置",subtype='FILE_PATH')
    speed:FloatProperty(name="速度",default=1.,min=.05,max=8.)
    scale:FloatProperty(name="位移倍率",default=1.,min=.001,max=100.)
    start:IntProperty(name="起始帧",default=1,min=0,max=1000000)
    loop:BoolProperty(name="循环曲线",default=False)
    root:BoolProperty(name="保留根运动",default=False)
    approx:BoolProperty(name="人形肌肉近似预览",default=True,description="按目标骨架方向和可调角度估算姿态，不能替代源 Avatar 的精确解算")
    fingers:BoolProperty(name="手指",default=True)
    scales:BoolProperty(name="变换缩放",default=False,description="仅应用已对应路径上的相对缩放")
    preserve:BoolProperty(name="保留初始姿态修正",default=True,description="把目标当前姿态旋转作为偏移。若目标正在播放其它动作，应先回到参考姿势")
    include_mesh:BoolProperty(name="含蒙皮网格和形态键",default=False)
    status:StringProperty(default='')
    last:StringProperty(default='',options={'HIDDEN'})
    report:StringProperty(default='')
    channels:CollectionProperty(type=MB_Channel)
    channel:StringProperty(name="变化通道")
    dest_bone:StringProperty(name="面骨")
    axis:EnumProperty(name="局部轴",items=[(k,k,'') for k in 'XYZ'])
    degrees:FloatProperty(name="每单位角度",min=-180,max=180,default=10.)
    advanced:BoolProperty(name='面部映射',default=False)

class MB_OT_run(bpy.types.Operator):
    bl_idname="motion_bridge.run"
    bl_label="动作工坊"
    bl_options={'REGISTER','UNDO'}
    mode:EnumProperty(items=[(k,k,'') for k in ('RIG','CHECK','BAKE','RESTORE','KEEP','REPORT')])

    def execute(self,context):
        s=context.scene.motion_bridge
        try:
            if self.mode=='RIG':
                rig=target(context)
                cfg=convert.load_map(absolute(s.config))
                b=mapping.bones_for(rig,cfg)
                s.target=rig
                shapes=convert.shape_targets(context.scene,rig)
                msg=f'已识别 {len(b)} 根语义骨骼，{len(shapes)} 个形态键'
                record(s,msg,'骨架  '+rig.name+'\n'+msg+'\n\n'+
                       '\n'.join(k+' → '+v for k,v in b.items())+
                       '\n\n未匹配\n'+'\n'.join(k for k in mapping.ALIASES if k not in b)+
                       '\n\n网格与形态键\n'+'\n'.join(x+' / '+v for x,v in shapes))
            elif self.mode=='RESTORE':
                if not s.last: raise ValueError('暂无导入前状态')
                bake.restore(context.scene)
                msg='已恢复导入前的动作、姿态和帧范围，烘焙结果仍在动作库中'
            elif self.mode=='KEEP':
                s.last=''
                msg='已保留当前动作并结束本次预览'
            elif self.mode=='REPORT':
                text=bpy.data.texts.get(s.report)
                if not text or not context.area: raise ValueError('请先检查骨架或动作')
                context.area.type='TEXT_EDITOR'
                context.area.spaces.active.text=text
                return {'FINISHED'}
            else:
                msg=run_plan(context,self.mode=='BAKE')
            s.status=msg;self.report({'INFO'},msg)
            return {'FINISHED'}
        except Exception as ex:
            s.status=str(ex);self.report({'ERROR'},s.status)
            return {'CANCELLED'}

class MB_OT_write(bpy.types.Operator):
    bl_idname="motion_bridge.write"
    bl_label="保存到新文件"
    filepath:StringProperty(subtype='FILE_PATH')
    mode:EnumProperty(items=[(k,k,'') for k in ('MAP','LINK','FBX')])
    filter_glob:StringProperty(default="*.json",options={'HIDDEN'})
    def invoke(self,context,event):
        self.filter_glob='*.fbx' if self.mode=='FBX' else '*.json'
        self.filepath=str(Path(bpy.path.abspath('//'))/('动作.fbx' if self.mode=='FBX' else '骨架映射.json'))
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}
    def execute(self,context):
        s=context.scene.motion_bridge
        try:
            if self.mode=='FBX':
                msg=fbx.export_fbx(context,target(context),bpy.path.ensure_ext(self.filepath,'.fbx'),s.include_mesh)
            else:
                s,rig,opts,cfg,clips=settings(context,True)
                out=convert.template(context.scene,rig,clips,cfg)
                if self.mode=='LINK':
                    if not s.channel or s.channel not in s.channels or s.channel not in out['face']:
                        raise ValueError('请先检查当前片段并选择变化通道')
                    if s.dest_bone not in rig.pose.bones or not s.degrees:
                        raise ValueError('请指定面骨与非零角度')
                    out['face'][s.channel]={'bone':s.dest_bone,'axis':s.axis,'degrees':s.degrees}
                path=Path(absolute(bpy.path.ensure_ext(self.filepath,'.json')))
                payload=json.dumps(out,ensure_ascii=False,allow_nan=False,indent=2)
                with path.open('x',encoding='utf-8') as stream: stream.write(payload)
                s.config=str(path)
                msg='已保存并载入 '+path.name
            s.status=msg;self.report({'INFO'},msg);return {'FINISHED'}
        except FileExistsError:
            s.status='目标文件已存在，请换一个新名称'
        except Exception as ex:
            s.status=str(ex)
        self.report({'ERROR'},s.status)
        return {'CANCELLED'}

class MB_PT_panel(bpy.types.Panel):
    bl_idname="MB_PT_motion_bridge"
    bl_label="永劫动作工坊  1.0"
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category="永劫动作"

    def draw(self,context):
        s=context.scene.motion_bridge
        col=self.layout.column(align=True)
        col.prop(s,'target')
        col.operator('motion_bridge.run',text='识别骨架与形态键',icon='ARMATURE_DATA').mode='RIG'
        box=self.layout.box()
        box.label(text='Animation/2   ·   JSON 或配对 BIN')
        box.menu("MB_MT_local",text="选择本机片段",icon="FILE_FOLDER")
        for name in ('clip','face','config'): box.prop(s,name)
        box.operator('motion_bridge.run',text='检查映射',icon='VIEWZOOM').mode='CHECK'
        if s.report: box.operator('motion_bridge.run',text='打开报告   ·   Shift F5 返回',icon='TEXT').mode='REPORT'
        box.operator('motion_bridge.write',text='另存映射模板').mode='MAP'
        box.prop(s,'advanced',icon='TRIA_DOWN' if s.advanced else 'TRIA_RIGHT',emboss=False)
        if s.advanced:
            box.label(text='仅连接已确认的面部通道')
            box.prop_search(s,'channel',s,'channels')
            try: box.prop_search(s,'dest_bone',target(context).data,'bones')
            except ValueError: box.prop(s,'dest_bone')
            row=box.row(align=True);row.prop(s,'axis');row.prop(s,'degrees')
            box.operator('motion_bridge.write',text='关联并另存新配置').mode='LINK'
        box=self.layout.box()
        box.prop(s,'approx')
        if s.approx: box.label(text='未使用原 Avatar，关节角度为估算',icon='INFO')
        box.prop(s,'preserve')
        row=box.row(align=True);row.prop(s,'start');row.prop(s,'speed')
        row=box.row();row.prop(s,'root');row.prop(s,'loop')
        row=box.row();row.prop(s,'fingers');row.prop(s,'scales')
        box.prop(s,'scale')
        if s.last:
            box.operator('motion_bridge.run',text='恢复导入前状态',icon='LOOP_BACK').mode='RESTORE'
            box.operator('motion_bridge.run',text='保留当前动作，结束预览').mode='KEEP'
        else:
            row=box.row();row.scale_y=1.4
            row.operator('motion_bridge.run',text='烘焙为新 Action',icon='ACTION').mode='BAKE'
        box=self.layout.box()
        box.prop(s,'include_mesh')
        box.operator('motion_bridge.write',text='导出当前动作 FBX',icon='EXPORT').mode='FBX'
        if s.status:
            box=self.layout.box()
            for j in range(0,min(180,len(s.status)),19): box.label(text=s.status[j:j+19])

classes=(MB_Channel,MB_Settings,MB_OT_pick,MB_MT_local,MB_OT_run,MB_OT_write,MB_PT_panel)
def register():
    for cls in classes: bpy.utils.register_class(cls)
    bpy.types.Scene.motion_bridge=PointerProperty(type=MB_Settings)
def unregister():
    del bpy.types.Scene.motion_bridge
    for cls in reversed(classes): bpy.utils.unregister_class(cls)

