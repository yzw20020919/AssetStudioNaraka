bl_info = {
    "name": "珍珠球体工具 · 通用选区",
    "description": "贴图识别、独立珠片、连片与沿边排珠，保留材质与蒙皮",
    "author": "Pearl Sphere Tools",
    "version": (2,0,0), "blender": (4,3,0),
    "location": "3D 视图 > N > 珍珠工具",
    "category": "Mesh",
}
from . import engine
from bpy.props import BoolProperty,FloatProperty,IntProperty,PointerProperty,EnumProperty,StringProperty
import bmesh
import bpy
import json
from collections import defaultdict, deque
from mathutils import Vector


UV_DATA_KEY = "pearl_uv_data"
PATCH_ID_ATTRIBUTE = "pearl_patch_id"

def _selected_face_indices(obj):
    mode = obj.mode
    if mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.ensure_lookup_table()
        selected = {
            face.index for face in bm.faces if face.select
        }
        return selected, mode
    return set(), mode


def _remap(value, minimum, maximum):
    if abs(maximum - minimum) <= 1e-12:
        return minimum
    return minimum + value * (maximum - minimum)


def _load_uv_data(mesh):
    raw = mesh.get(UV_DATA_KEY)
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _save_uv_data(mesh, data):
    mesh[UV_DATA_KEY] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _all_selected_patch_ids(obj, selected_faces):
    mesh = obj.data
    attribute = mesh.attributes.get(PATCH_ID_ATTRIBUTE)
    if attribute is None:
        return set()
    if selected_faces:
        return {
            int(attribute.data[index].value)
            for index in selected_faces
            if int(attribute.data[index].value) > 0
        }
    return {
        int(item.value)
        for item in attribute.data
        if int(item.value) > 0
    }


class PEARL_OT_scale_circular_uv(bpy.types.Operator):
    bl_idname = "pearl.scale_circular_uv"
    bl_label = "设置圆形 UV 大小"
    bl_description = (
        "Set selected pearl-sphere UV diameter from 0 to 100 percent "
        "of the original card UV region"
    )
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return (
            context.mode in {"OBJECT", "EDIT_MESH"}
            and context.active_object is not None
            and context.active_object.type == "MESH"
        )

    def execute(self, context):
        obj = context.active_object
        mesh = obj.data
        scale = float(context.scene.pearl_uv_scale)

        selected_faces, original_mode = _selected_face_indices(obj)
        if original_mode == "EDIT" and not selected_faces:
            self.report({"ERROR"}, "请先选择至少一个珍珠球体面")
            return {"CANCELLED"}
        if original_mode == "EDIT":
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except RuntimeError:
                pass

        patch_ids = _all_selected_patch_ids(obj, selected_faces)
        if not patch_ids:
            self.report(
                {"ERROR"},
                "没有选中插件生成的珍珠球体",
            )
            return {"CANCELLED"}

        attribute = mesh.attributes.get(PATCH_ID_ATTRIBUTE)
        if attribute is None:
            self.report({"ERROR"}, "缺少珍珠球体面片编号")
            return {"CANCELLED"}

        vertices_by_patch = defaultdict(set)
        loops_by_patch = defaultdict(list)
        for polygon in mesh.polygons:
            patch_id = int(attribute.data[polygon.index].value)
            if patch_id in patch_ids:
                loops_by_patch[patch_id].extend(polygon.loop_indices)
                vertices_by_patch[patch_id].update(
                    polygon.vertices
                )

        uv_data = _load_uv_data(mesh)
        uv_names = [layer.name for layer in mesh.uv_layers]
        processed = 0

        for patch_id in patch_ids:
            meta = uv_data.get(str(patch_id))
            patch_vertices = vertices_by_patch[patch_id]
            if not meta or not patch_vertices:
                continue

            center = Vector(meta["center"])
            radius = max(float(meta["radius"]), 1e-12)
            basis_x = Vector(meta["basis_x"]).normalized()
            basis_y = Vector(meta["basis_y"]).normalized()
            if meta.get("world_basis"):
                basis_x=Vector(meta["basis_x"])
                basis_y=Vector(meta["basis_y"])
            regions = meta["uv_regions"]

            radial = {}
            for vertex_index in patch_vertices:
                delta = mesh.vertices[vertex_index].co - center
                u = max(
                    0.0,
                    min(
                        1.0,
                        0.5
                        + 0.5
                        * delta.dot(basis_x)
                        / radius,
                    ),
                )
                v = max(
                    0.0,
                    min(
                        1.0,
                        0.5
                        + 0.5
                        * delta.dot(basis_y)
                        / radius,
                    ),
                )
                radial[vertex_index] = (
                    0.5 + (u - 0.5) * scale,
                    0.5 + (v - 0.5) * scale,
                )

            for loop_index in loops_by_patch[patch_id]:
                loop=mesh.loops[loop_index]
                if loop.vertex_index not in radial:
                    continue
                u, v = radial[loop.vertex_index]
                for layer_name in uv_names:
                    region = regions.get(layer_name)
                    if region is None:
                        continue
                    min_u, min_v, max_u, max_v = region
                    mat=meta.get("uv_mat",{}).get(layer_name)
                    if mat:
                        du=2*u-1; dv=2*v-1
                        mesh.uv_layers[layer_name].data[loop_index].uv=(
                            (min_u+max_u)/2+du*mat[0][0]+dv*mat[0][1],
                            (min_v+max_v)/2+du*mat[1][0]+dv*mat[1][1])
                        continue
                    mesh.uv_layers[layer_name].data[
                        loop_index
                    ].uv = (
                        _remap(u, min_u, max_u),
                        _remap(v, min_v, max_v),
                    )
            processed += 1

        mesh.update()
        if processed == 0:
            self.report(
                {"ERROR"},
                "选中球体缺少插件生成的 UV 数据",
            )
            return {"CANCELLED"}

        self.report(
            {"INFO"},
            f"已把 {processed} 个球体 UV 直径设置为 {scale:.3f}",
        )
        return {"FINISHED"}


class PEARL_OT_ss1_necklace(bpy.types.Operator):
    bl_idname = 'pearl.ss1_necklace'
    bl_label = 'SS1 项链转实体珍珠'
    bl_description = '选中季莹莹 SS1 的 body02，沿原 UV 还原整圈珍珠并保留蒙皮与洗练。已处理的网格不会重复转换'
    bl_options = {'REGISTER','UNDO'}

    @classmethod
    def poll(cls, context):
        ob=context.active_object
        return ob is not None and ob.type=='MESH' and context.mode=='OBJECT' and ob.is_editable and not ob.get("_pg_batch") and not engine.last_of(ob) and not engine.preview_of(ob) and not ob.data.get('ss1_pearls')

    def execute(self, context):
        from .ss1 import convert
        sc=context.scene
        try:
            result=convert(context.active_object,sc.pearl_sphere_segments,sc.pearl_sphere_rings)
        except Exception as err:
            self.report({'ERROR'},str(err) or '无法安全识别当前项链')
            return {'CANCELLED'}
        self.report({'INFO'}, '已生成 %d 颗珍珠并保留原材质及骨骼权重' % result['count'])
        return {'FINISHED'}


class PearlSettings(bpy.types.PropertyGroup):
    mode:EnumProperty(name='来源',items=[
        ('UV','贴图珠链','从活动材质的透明或颜色通道识别圆珠'),
        ('CARD','独立方片','一个独立四边面或一对三角面生成一颗'),
        ('PATCH','每个连片一颗','仅限编辑模式，按相连的选中面分组；遮罩会覆盖每个选中连片'),
        ('LINE','沿边排珠','在选中的连续边上等距生成，不遮原面')],default='UV')
    image:PointerProperty(name='贴图',type=bpy.types.Image,description='留空时从当前材质自动查找透明贴图')
    uv_name:StringProperty(name='UV 层',description='留空时优先使用图像节点直接连接的 UV 或渲染 UV')
    channel:EnumProperty(name='识别通道',items=[('A','Alpha 透明度',''),('R','红色 R',''),('G','绿色 G',''),('B','蓝色 B',''),('L','亮色珠 · 亮度',''),('INV','暗色珠 · 反向亮度','')])
    threshold:FloatProperty(name='阈值',min=.01,max=.99,default=.38,description='通道值高于此值的区域作为候选')
    roundness:FloatProperty(name='圆度下限',min=.1,max=1.,default=.78,description='提高可少选花瓣，降低可识别扁珠和粘连珠')
    lo:FloatProperty(name='最小半径',min=1.,max=512.,default=3.4,description='贴图中的珠子半径，像素')
    hi:FloatProperty(name='最大半径',min=1.,max=512.,default=10.6,description='贴图中的珠子半径，像素')
    limit:IntProperty(name='单批上限',min=1,max=5000,default=1500)
    scale:FloatProperty(name='半径倍率',min=.05,max=5.,default=.97)
    lift:FloatProperty(name='沿法线偏移',description='按珠半径计算，负值向内。双面重叠珠取两面中点',min=-5.,max=5.,default=.32)
    erase:FloatProperty(name='遮罩倍率',min=.5,max=1.5,default=1.12,description='对原贴图圆珠的遮罩范围，过大会遮到邻近花饰')
    hide_old:BoolProperty(name='遮住原珠',default=True,description='仅对选中的区域增加材质遮罩。实体模式不显示透明效果')
    uv_fraction:FloatProperty(name='取色范围',description='以珠心为圆心，按原图案的半径采样',min=.01,max=1.,default=.36)
    step_mm:FloatProperty(name='间距 mm',min=.01,max=10000.,default=4.5)
    diameter_mm:FloatProperty(name='直径 mm',min=.01,max=10000.,default=3.8)
    segments:IntProperty(name='经向段数',min=6,max=48,default=16)
    rings:IntProperty(name='纬向环数',min=4,max=32,default=10)
    spacing:BoolProperty(name='相邻珠自动缩小防重叠',default=True)
    xray:BoolProperty(name='预览显示在前',default=False,description='勾选后也能看见背面的珠点')
    original:BoolProperty(name='沿用原材质和 UV 取色',default=True,description='不勾选则使用柔白材质，独立于原衣装调色')

class PEARL_OT_general(bpy.types.Operator):
    bl_idname='pearl.general'
    bl_label='通用珍珠 · 扫描选区并预览'
    bl_options={'UNDO'}
    action:EnumProperty(items=[('SCAN','扫描选区并预览',''),('SOURCE','选择源物体',''),('DROP','排除选中',''),('KEEP','仅留选中',''),('ALL','更新预览',''),('APPLY','确认生成',''),('CANCEL','取消预览',''),('REVERT','撤回上一批','')],default='SCAN')
    @classmethod
    def poll(cls,c):
        return c.active_object is not None and c.active_object.type=='MESH' and c.mode in {'OBJECT','EDIT_MESH'}
    @classmethod
    def description(cls,c,p):
        return {'SCAN':'优先进入编辑模式选择目标面，物体模式会扫描整个活动材质','DROP':'选择预览球上的任意点或面即可整颗排除','KEEP':'只保留选中预览球','ALL':'根据当前半径和偏移重新绘制预览','APPLY':'创建独立球体网格并继承源物体蒙皮，按选项遮住扁珠','CANCEL':'删除预览并返回源物体','REVERT':'撤回最近一批生成的球体及对应遮罩'}.get(p.action,'珍珠工具')
    def execute(self,c):
        ob=c.active_object;cfg=c.scene.pearl_general
        p=engine.preview_of(ob);a=self.action
        try:
            if a=='SOURCE':
                if not ob.parent or not (ob.get('_pg_batch') or '_pg_preview' in ob):raise ValueError('请选中珍珠批次')
                engine.leave_edit();engine.focus(ob.parent);return {'FINISHED'}
            if a=='SCAN':p=engine.prepare(ob,cfg)
            elif a=='REVERT':
                if p:raise ValueError('请先取消预览')
                engine.revert(ob);self.report({'INFO'},'已撤回最近一批及其遮罩');return {'FINISHED'}
            elif not p:raise ValueError('请先识别珠链并预览')
            elif a=='CANCEL':engine.cancel(p);return {'FINISHED'}
            elif a=='APPLY':
                ch=engine.commit(p,cfg)
                if ch.get('_pg_no_material'):self.report({'WARNING'},'原物体没有材质，已保留原片。添加材质后可重新生成')
                missing=ch['_pg_unbound']
                self.report({'WARNING'} if missing else {'INFO'},'已生成 %d 颗实体珍珠'%ch['_pg_count']+('，其中 %d 颗未找到骨骼权重'%missing if missing else ''))
                return {'FINISHED'}
            else:p=engine.update(p,cfg,a)
            self.report({'INFO'},'候选 %d 颗 · 编辑预览可排除花饰'%len(json.loads(p['_pg_preview'])['items']))
            return {'FINISHED'}
        except Exception as exc:
            self.report({'ERROR'},str(exc) or '操作失败，请检查源网格和选区')
            return {'CANCELLED'}

def act(layout,text,a,icon='NONE'):
    layout.operator('pearl.general',text=text,icon=icon).action=a

def geom(box,cfg):
    row=box.row(align=True);row.prop(cfg,'scale');row.prop(cfg,'lift')
    box.prop(cfg,'spacing')
    row=box.row(align=True);row.prop(cfg,'segments');row.prop(cfg,'rings')
    box.prop(cfg,'original')
    if cfg.original:box.prop(cfg,'uv_fraction',slider=True)

class PEARL_PT_tools(bpy.types.Panel):
    bl_label='通用珍珠  2.0'
    bl_idname='PEARL_PT_tools'
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category='珍珠工具'
    def draw(self,c):
        lay=self.layout;sc=c.scene;cfg=sc.pearl_general;ob=c.active_object
        if not ob or ob.type!='MESH':
            lay.label(text='请选择衣装或饰品网格',icon='INFO');return
        p=engine.preview_of(ob)
        if p:
            box=lay.box()
            box.label(text='候选 %d 颗'%p.get('_pg_size',0),icon='VIEWZOOM')
            box.label(text='Tab 编辑，悬停珠子按 L 选中')
            r=box.row(align=True)
            r.enabled=(p.mode=='EDIT')
            act(r,'排除选中','DROP');act(r,'仅留选中','KEEP')
            box.prop(cfg,'xray')
            geom(box,cfg);act(box,'更新大小和位置','ALL','FILE_REFRESH')
            mode=p.get('_pg_mode')
            if mode!='LINE' and p.parent and not p.parent.active_material:
                box.label(text='原网格无材质，保留原片',icon='INFO')
            elif mode!='LINE':
                box.prop(cfg,'hide_old')
                if cfg.hide_old and mode=='UV':box.prop(cfg,'erase')
                if cfg.hide_old and mode=='PATCH':box.label(text='将遮住选中连片的整面',icon='ERROR')
            r=lay.row(align=True);r.scale_y=1.35
            act(r,'确认生成','APPLY','CHECKMARK');act(r,'取消','CANCEL','X')
            return
        latest=engine.last_of(ob)
        if not ob.get('_pg_batch'):
            box=lay.box();box.prop(cfg,'mode')
            if cfg.mode=='LINE':
                box.label(text='编辑模式 · 选择无分叉的边链')
                r=box.row(align=True);r.prop(cfg,'diameter_mm');r.prop(cfg,'step_mm')
            else:
                box.label(text='活动材质 · '+(ob.active_material.name if ob.active_material else '无'))
                if c.mode=='EDIT_MESH':box.label(text='仅扫描选中面',icon='FACESEL')
                elif cfg.mode=='PATCH':box.label(text='进入编辑模式选择珠片',icon='INFO')
                else:box.label(text='当前将扫描整个活动材质',icon='INFO')
            if cfg.mode=='UV':
                box.prop(cfg,'image',text='贴图')
                if not cfg.image:
                    img,_=engine.resolve_image(ob.active_material,cfg)
                    box.label(text='自动 · '+(img.name if img else '未找到贴图'))
                box.prop_search(cfg,'uv_name',ob.data,'uv_layers',text='UV 层')
                box.prop(cfg,'channel')
                box.prop(cfg,'threshold',slider=True)
                box.prop(cfg,'roundness',slider=True)
                box.label(text='贴图半径  /  像素')
                r=box.row(align=True);r.prop(cfg,'lo',text='最小');r.prop(cfg,'hi',text='最大')
            box.prop(cfg,'limit')
            row=lay.row();row.scale_y=1.35;act(row,'扫描并预览','SCAN','VIEWZOOM')
        else:
            lay.label(text='本批 %d 颗'%ob.get('_pg_count',0),icon='MESH_UVSPHERE')
            if ob.parent:lay.label(text='源物体 · '+ob.parent.name)
            if ob.parent:act(lay,'选择源物体，继续添加','SOURCE','RESTRICT_SELECT_OFF')
        if UV_DATA_KEY in ob.data:
            box=lay.box();box.prop(sc,'pearl_uv_scale',text='圆形 UV 比例',slider=True)
            box.operator('pearl.scale_circular_uv')
        if latest:
            box=lay.box();box.label(text='最近 · '+latest.name)
            row=box.row();row.enabled=ob==latest or not ob.get('_pg_batch')
            act(row,'撤回上一批和遮罩','REVERT','LOOP_BACK')

class PEARL_PT_legacy(bpy.types.Panel):
    bl_label='旧版项链工具'
    bl_parent_id='PEARL_PT_tools'
    bl_space_type='VIEW_3D'
    bl_region_type='UI'
    bl_category='珍珠工具'
    bl_options={'DEFAULT_CLOSED'}
    def draw(self,c):
        box=self.layout
        box.label(text='仅供未转换的 SS1 项链使用')
        box.prop(c.scene,'pearl_sphere_segments')
        box.prop(c.scene,'pearl_sphere_rings')
        box.operator('pearl.ss1_necklace')

def pearl_menu(self,c):
    act(self.layout,'通用珍珠 · 扫描并预览','SCAN','MESH_UVSPHERE')

CLASSES=(PearlSettings,PEARL_OT_scale_circular_uv,PEARL_OT_ss1_necklace,PEARL_OT_general,PEARL_PT_tools,PEARL_PT_legacy)
def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.pearl_general=PointerProperty(type=PearlSettings)
    bpy.types.VIEW3D_MT_object.append(pearl_menu)
    bpy.types.Scene.pearl_uv_scale = bpy.props.FloatProperty(
        name="UV Diameter",
        description="Circular UV diameter relative to the original card",
        default=.36,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )
    bpy.types.Scene.pearl_sphere_segments = bpy.props.IntProperty(
        name="球体横向段数",
        default=18,
        min=6,
        max=48,
    )
    bpy.types.Scene.pearl_sphere_rings = bpy.props.IntProperty(
        name="球体纵向环数",
        default=12,
        min=4,
        max=24,
    )


def unregister():
    bpy.types.VIEW3D_MT_object.remove(pearl_menu)
    del bpy.types.Scene.pearl_general
    del bpy.types.Scene.pearl_uv_scale
    del bpy.types.Scene.pearl_sphere_segments
    del bpy.types.Scene.pearl_sphere_rings
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)

