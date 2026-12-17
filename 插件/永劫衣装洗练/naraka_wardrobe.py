"""Native, reversible material controls for Blender. No network, handlers, or drivers."""
bl_info = {
    "name": "永劫衣装洗练 | Naraka Wardrobe",
    "author": "Codex", "version": (3, 3, 0), "blender": (4, 3, 0),
    "location": "3D View > Sidebar > 永劫洗练",
    "description": "衣装配置 3.3 · RGBA 分区、动态款式、分件、形态与外观方案。兼容原有洗练工程。",
    "category": "Material",
}
import bpy
import json
import math
import random
from pathlib import Path
from bpy.props import StringProperty, EnumProperty, IntProperty, BoolProperty
from bpy_extras.io_utils import ImportHelper, ExportHelper

GROUPS = {"metal":"珠链与鞋履","dress":"缎面内裙","lace":"贴身裙纱","arm":"肩袖","tail":"裙摆拖尾",
          "sock":"丝袜","trim":"蕾丝包边","veil":"头纱","crown":"发冠与耳饰"}
ROLES = {"银链 · 蓝晶":"metal","深蓝渐变":"dress","星纱":"lace","泡袖":"arm","拖尾":"tail",
         "长袜":"sock","镂空卷边":"trim","雾纱刺绣":"veil","蓝钻与白银":"crown"}
K = "naw1_"
CTRL = K+"control"
SOURCE = K+"source"
ID = K+"id"
LABEL = K+"label"
LOCK = K+"lock"
LINK = K+"link"
SCHEMA = "Naraka.Wardrobe/1"
WHITE=(1.,1.,1.,1.)

def linear(h):
    def chan(i):
        val=i/255.
        return val/12.92 if val<=0.04045 else ((val+.055)/1.055)**2.4
    return tuple(chan(x) for x in bytes.fromhex(h.lstrip("#")))+(1.,)

def origin(m):
    return m.get(SOURCE) or m

def part_id(m):
    """Copied SS1 slots can have #2 suffixes. Keep generic material names intact."""
    part,sep,index=m[ID].rpartition('#')
    return part if sep and index.isdecimal() and part in GROUPS else m[ID]

def role(m):
    src=origin(m)
    tag=src.get(K+'kind')
    if tag in GROUPS:return tag
    name=src.name
    if name.startswith(("MAT_叠玉","MAT_JYY")):
        return next((k for token,k in ROLES.items() if token in name),None)

def upstream(socket):
    if socket.is_linked:
        return socket.links[0].from_socket
    return socket.default_value[:] if hasattr(socket.default_value,"__len__") else socket.default_value

def before(socket):
    if not socket.is_linked:
        raise ValueError("此工程的材质连线已变化，改用通用接入")
    return socket.links[0].from_node

def principal(mat):
    if mat and mat.node_tree:
        nodes=mat.node_tree.nodes
        outs=[o for o in nodes if o.type=='OUTPUT_MATERIAL' and o.is_active_output]
        if not outs:return None
        todo=[outs[0]];seen=set();targets=[]
        while todo:
            n=todo.pop()
            if n in seen: continue
            seen.add(n)
            if n.type=='BSDF_PRINCIPLED':
                targets.append(n)
            else:
                todo.extend(a.from_node for i in n.inputs if i.type=='SHADER' for a in i.links)
        if len(targets)==1:return targets[0]

def node_ctrl(m):
    if m and m.get(ID) and m.node_tree:
        return next((n for n in m.node_tree.nodes if n.get(CTRL) and n.type=='GROUP' and n.node_tree),None)

class Knob:
    def __init__(self,name,value,low,high):
        self.name,self.value,self.low,self.high=name,value,low,high

class Setup:
    """Create one native control node per material. Preserve existing UVs, normals and maps."""
    def __init__(self,m):
        self.m=m
        self.t=m.node_tree
        self.p=principal(m)
        if not self.p:raise ValueError("需要单一路径的原理化 BSDF 材质")
        self.inputs={}
        self.pending=[]
        self.new=[]
        self.tree=None

    def knob(self,name,v,lo=0.,hi=1.):
        if name not in self.inputs:self.inputs[name]=Knob(name,v,lo,hi)
        return self.inputs[name]

    def node(self,t,label):
        n=self.t.nodes.new('ShaderNode'+t)
        n.label=label;n.select=False
        self.new.append(n)
        return n

    def wire(self,v,s):
        if isinstance(v,Knob):
            for l in list(s.links):self.t.links.remove(l)
            self.pending.append((v.name,s))
        elif isinstance(v,bpy.types.NodeSocket):
            self.t.links.new(v,s)
        else:
            for l in list(s.links):self.t.links.remove(l)
            s.default_value=v

    def find(self,label):
        n=next((v for v in self.t.nodes if v.label==label),None)
        if n is None:raise ValueError("找不到「"+label+"」，可改用通用接入")
        return n

    def math(self,op,a,b,clamp=False):
        z=self.node('Math','洗练 · '+op);z.operation=op;z.use_clamp=clamp
        self.wire(a,z.inputs[0]);self.wire(b,z.inputs[1])
        return z.outputs[0]

    def mul(self,a,b,cap=False):return self.math('MULTIPLY',a,b,cap)
    def add(self,a,b,cap=False):return self.math('ADD',a,b,cap)
    def vector(self,a,b,c):
        n=self.node("CombineXYZ","洗练 · 向量")
        for i,v in enumerate((a,b,c)):self.wire(v,n.inputs[i])
        return n.outputs[0]

    def mix(self,f,a,b,op='MIX'):
        n=self.node('MixRGB','洗练 · 着色');n.blend_type=op
        for i,v in enumerate((f,a,b)):self.wire(v,n.inputs[i])
        return n.outputs[0]

    def replace(self,socket,name):
        if socket.is_linked:raise ValueError("保护已有连线，请用通用接入")
        self.wire(self.knob(name,upstream(socket)),socket)

    def pair(self,n,label1,label2):
        self.replace(n.inputs[1],label1);self.replace(n.inputs[2],label2)

    def atlas(self,label,name,cols,rows,maximum,scale=None):
        # Base tile offset includes the original half-texel margin.
        atlas=before(self.find(label).inputs[0])
        if atlas.type!='VECT_MATH' or atlas.operation!='MULTIPLY_ADD':raise ValueError('花纹图集连线不匹配')
        size=atlas.inputs[1].default_value
        if abs(size[0]*cols-1)>.03 or abs(size[1]*rows-1)>.03:raise ValueError("花纹图集尺寸不匹配")
        x,y,z=atlas.inputs[2].default_value[:]
        orig=round(x*cols)+cols*round(y*rows)
        i=self.knob(name,int(orig+1),1,maximum)
        j=self.add(i,-1.)
        ix=self.math('MODULO',j,float(cols))
        iy=self.math('FLOOR',self.mul(j,1./cols),0.)
        dx=self.add(self.mul(ix,1./cols),x-round(x*cols)/cols)
        dy=self.add(self.mul(iy,1./rows),y-round(y*rows)/rows)
        self.wire(self.vector(dx,dy,z),atlas.inputs[2])
        density=before(before(atlas.inputs[0]).inputs[0])
        if scale:
            a,b,c=density.inputs[1].default_value[:]
            self.wire(self.vector(self.mul(scale,a),self.mul(scale,b),c),density.inputs[1])
        return density

    def stockings(self):
        p=self.p.inputs
        mix=before(p['Base Color'])
        self.pair(mix,'袜身底色','花纹颜色')
        edge=before(mix.inputs[0])
        if edge.type!='MATH' or edge.operation!='MAXIMUM':raise ValueError("袜纹遮罩连线不匹配")
        # Translate the cuff along V together with the upper cutoff. UV0 is continuous from toe to thigh.
        length=self.knob('袜长',1.,.16,1.)
        base=self.knob('底纱浓度',.18)
        opacity=self.knob('花纹浓度',.32)
        strength=self.knob('袜身纹样',1.)
        trim=self.knob('袜口纹样',1.)
        repeat=self.knob('纹样密度',1.,.25,3.)
        tilt=self.knob('袜口倾斜',0.,-.08,.08)
        data=self.atlas('丝线花纹','袜身图案',2,2,4,repeat)
        band=self.atlas('袜沿蕾丝','袜口图案',2,2,4)
        pair=before(data.inputs[0]);u=upstream(pair.inputs[0]);v=upstream(pair.inputs[1])
        shift=self.add(self.math('SUBTRACT',1.,length),self.mul(tilt,self.add(u,-.5)))
        new_v=self.add(v,shift)
        self.wire(self.vector(u,new_v,0.),band.inputs[0])
        for i,level in enumerate((strength,trim)):
            sub=before(edge.inputs[i])
            fade=before(sub.inputs[1])
            self.wire(new_v,fade.inputs[0])
            self.wire(self.mul(sub.outputs[0],level),edge.inputs[i])
        # 0.98 is just beyond the last UV row in the source asset.
        clip=self.mul(self.math('SUBTRACT',.98,new_v),350.,True)
        alpha=self.add(base,self.mul(edge.outputs[0],opacity),True)
        # Optional non-repeating hem. Keep the reference look at zero.
        natural=self.knob('单层袜沿',0,0,1)
        hem_tex=self.find('袜沿蕾丝')
        tile=before(hem_tex.inputs[0])
        repeat_uv=before(tile.inputs[0])
        separated=self.node('SeparateXYZ','袜沿 · 单次纵向采样')
        self.wire(band.outputs[0],separated.inputs[0])
        su=self.math('FRACT',separated.outputs[0],0.)
        sv=self.add(self.mul(separated.outputs[1],1.,True),0.)
        sv=self.add(self.mul(sv,.996),.002)
        local=self.vector(su,sv,0.)
        self.wire(self.mix(natural,repeat_uv.outputs[0],local),tile.inputs[0])
        split=self.node('SeparateColor','袜口 · 绣线')
        self.wire(hem_tex.outputs[0],split.inputs[0])
        border=self.mul(split.outputs[2],trim)
        hem_a=hem_tex.outputs[1]
        first=upstream(edge.inputs[0])
        motif=self.add(self.mul(first,hem_a),border,True)
        cut=self.add(self.mul(hem_a,base),self.mul(motif,opacity),True)
        self.wire(self.mix(natural,edge.outputs[0],motif),mix.inputs[0])
        self.wire(self.mul(clip,self.mix(natural,alpha,cut)),p['Alpha'])

    def known(self,kind):
        p=self.p.inputs
        if kind=='metal':
            self.pair(self.find('银白与香槟金'),'银饰','镶边')
            self.pair(before(self.find('蓝晶镶口').inputs[2]),'宝石暗面','宝石亮面')
            self.replace(p['Emission Color'],'宝石辉光')
        elif kind=='dress':
            self.pair(self.find('海蓝渐变'),'深色','浅色')
            self.replace(self.find('星光').inputs[2],'星屑')
            self.replace(p['Emission Color'],'微光')
        elif kind in ('lace','arm','tail'):
            self.pair(self.find({'lace':'银纱渐变','arm':'冰纱至银灰','tail':'裙尾渐变'}[kind]),'深色','浅色')
            self.pair(before(self.find('花边和星屑').inputs[2]),'点缀','绣线')
            self.replace(p['Emission Color'],'微光')
            self.atlas('银线 · 图案法线与轮廓','刺绣图案',4,2,2,self.knob('纹样密度',1.,.35,2.8))
        elif kind=='trim':
            self.pair(before(p['Base Color']),'包边','绣线')
            self.atlas('蕾丝图集','蕾丝图案',4,2,3,self.knob('纹样密度',1.,.4,2.8))
            self.replace(p['Emission Color'],'微光')
        elif kind=='sock':self.stockings()
        else:self.generic(None,False)

    def generic(self,mask,custom=True):
        p=self.p.inputs
        base=upstream(p['Base Color'])
        colored=base
        if custom:
            grey=self.node('RGBToBW','洗练 · 明暗')
            self.wire(base,grey.inputs[0])
            colored=self.mix(self.knob('去原色',0.),base,grey.outputs[0])
        if mask:
            img=self.t.nodes.get(mask)
            if img is None or img.type!='TEX_IMAGE' or not img.image:raise ValueError("请重新选择遮罩贴图")
            split=self.node('SeparateColor','洗练 · 原图通道')
            self.wire(img.outputs[0],split.inputs[0])
            dye=WHITE
            for key,channel in zip('RGBA',[*list(split.outputs)[:3],img.outputs[1]]):
                dye=self.mix(channel,dye,self.knob(key+' 区',WHITE))
                if key=='B':
                    prev=dye
            dye=self.mix(self.knob('启用 A 区',0.),prev,dye)
        else:dye=self.knob('染色',WHITE)
        colored=self.mix(1.,colored,dye,'MULTIPLY')
        colored=self.mix(1.,colored,self.knob('明度',1.,0.,4.),'MULTIPLY')
        result=self.mix(self.knob('染色量',1.),base,colored)
        self.wire(result,p['Base Color'])
        em=upstream(p['Emission Color'])
        if isinstance(em,bpy.types.NodeSocket) and em==base:self.wire(result,p['Emission Color'])

    def standard_surface(self):
        p=self.p.inputs
        for k,title in [('Roughness','粗糙偏移'),('Metallic','金属偏移')]:
            self.wire(self.add(upstream(p[k]),self.knob(title,0.,-1.,1.),True),p[k])
        if p['Emission Strength'].is_linked or p['Emission Strength'].default_value>0:
            s=p['Emission Strength']
            self.wire(self.mul(upstream(s),self.knob('辉光倍率',1.,0.,5.)),s)
        s=p['Alpha']
        self.wire(self.mul(upstream(s),self.knob('不透明倍率',1.,0.,3.),True),s)
    def finish(self,standard=True):
        if standard:self.standard_surface()
        tree=self.tree=bpy.data.node_groups.new('洗练 · '+self.m[LABEL],'ShaderNodeTree')
        tree.description='材质分区控制。所有数值保存在工程中。'
        for k in self.inputs.values():
            kind='NodeSocketColor' if isinstance(k.value,tuple) else 'NodeSocketInt' if type(k.value)==int else 'NodeSocketFloat'
            a=tree.interface.new_socket(name=k.name,in_out='INPUT',socket_type=kind)
            if kind!='NodeSocketColor':a.min_value=k.low;a.max_value=k.high
            a.default_value=k.value
            tree.interface.new_socket(name=k.name,in_out='OUTPUT',socket_type=kind)
        inp=tree.nodes.new('NodeGroupInput');out=tree.nodes.new('NodeGroupOutput')
        inp.location=(-240,0);out.location=(120,0)
        for k in self.inputs:tree.links.new(inp.outputs[k],out.inputs[k])
        top=max((n.location.y for n in self.t.nodes),default=0)+300
        for i,n in enumerate(reversed(self.new)):
            n.hide=True;n.location=(self.p.location.x-180-(i//10)*215,top+(i%10)*54)
        ui=self.node('Group','永劫洗练 · '+self.m[LABEL])
        ui.node_tree=tree;ui[CTRL]=True;ui.width=245
        ui.location=(self.p.location.x-300-(1+len(self.new)//10)*215,top+550)
        ui.use_custom_color=True;ui.color=(.07,.29,.35)
        for k,s in self.pending:self.t.links.new(ui.outputs[k],s)
        return ui


MASKS={
 'metal':('body02_lv_ss1_area_mask.png','UV0',('胸前链饰','臂链')),
 'arm':('body05_lv_ss1_mask.png','UV1',('前襟','后肩','泡袖','长袖')),
 'tail':('cloth03_lv_ss1_mask.png','UV0',('短腰纱','中段纱','长拖尾')),
}
S1={'Outfit_Main_2048':'主衣','Outfit_Sheer_1024':'薄纱','Outfit_Sequins_2048':'饰片','Gems_1024':'宝石'}
def native_kind(m):
    kind=role(m)
    if kind:return kind
    if origin(m).name.startswith("S1 / "):
        return next(('s1'+str(i) for i,k in enumerate(S1) if k in origin(m).name),None)

def folder_candidates():
    root=bpy.context.window_manager.naw_root
    if root:yield Path(bpy.path.abspath(root))
    if bpy.data.filepath:
        path=Path(bpy.data.filepath)
        yield path.parent
        yield path.parent.parent

def keep_mask(im,suffix):
    # A packed image still disappears from .blend if its last node is removed.
    if im.is_editable:
        im[K+'mask']=suffix
        im.use_fake_user=True
    return im

def mask_image(suffix, folders=None):
    name="NW "+suffix
    for im in bpy.data.images:
        if im.get(K+'mask')==suffix and im.packed_file:return keep_mask(im,suffix)
    # Recovery for older files where a copied image lost its custom properties.
    for im in bpy.data.images:
        if im.packed_file and (im.name==name or im.name.startswith(name+'.')) and im.alpha_mode=='CHANNEL_PACKED' and im.colorspace_settings.name=='Non-Color':
            return keep_mask(im,suffix)
    for folder in (folder_candidates() if folders is None else folders):
        for base in (folder/'04_原始通道与材质'/'衣装与权重',folder/'衣装与权重',folder,folder/'textures'):
            if not base.is_dir():continue
            f=next(base.glob('*jiyingying_'+suffix),base/suffix)
            if f.is_file():
                im=bpy.data.images.load(str(f),check_existing=False)
                im.name=name;im[K+'mask']=suffix
                im.alpha_mode='CHANNEL_PACKED';im.colorspace_settings.name='Non-Color'
                im.pack();im.filepath='//textures/'+suffix
                return keep_mask(im,suffix)

def check_maps(mat,kind,items):
    """Validate only the channels this particular SS1 material needs. Tiled UVs are valid."""
    import numpy as np
    layers={'UV0'}
    if kind in MASKS:layers.add(MASKS[kind][1])
    for n in mat.node_tree.nodes:
        if n.type in {'UVMAP','NORMAL_MAP'} and n.uv_map:layers.add(n.uv_map)
        if n.type!='TEX_IMAGE' or not any(s.is_linked for s in n.outputs):continue
        im=n.image
        if not im or (im.source=='FILE' and not im.packed_file and not Path(bpy.path.abspath(im.filepath,library=im.library)).is_file()):
            raise ValueError(GROUPS[kind]+'缺失贴图 · '+(im.name if im else n.label or n.name))
    for o,_ in items:
        for label in sorted(layers):
            uv=o.data.uv_layers.get(label)
            if uv is None or not len(uv.data):
                raise ValueError(o.name+' 缺少 '+label+'，请从原版恢复对应 UV 层')
            coords=np.empty((len(uv.data),2),dtype=np.float32)
            uv.data.foreach_get('uv',coords.ravel())
            if not np.isfinite(coords).all() or not np.ptp(coords,axis=0).all():
                raise ValueError(o.name+' 的 '+label+' 含无效坐标或整层塌缩')
            if label=='UV0' and not uv.active_render:
                raise ValueError(o.name+' 请将 UV0 设为渲染活动 UV')

def bound_mask(m,kind):
    if kind not in MASKS:return
    for n in m.node_tree.nodes:
        if n.type=='TEX_IMAGE' and n.image and (n.image.get(K+'mask')==MASKS[kind][0] or n.label=='分区显隐 · '+MASKS[kind][1]):
            return n

def check_bindings(c):
    mats=bindings(c)
    slots={m:[] for m in mats}
    for ob in objects(c):
        for i,s in enumerate(ob.material_slots):
            if s.material in slots:slots[s.material].append((ob,i))
    for m,items in slots.items():
        kind=part_id(m)
        if kind not in GROUPS:continue
        check_maps(m,kind,items)
        ctrl=node_ctrl(m)
        for socket in ctrl.outputs:
            if not socket.is_linked:raise ValueError(m[LABEL]+' 的控件未连接 · '+socket.name)
        if kind in MASKS:
            suffix,uv,keys=MASKS[kind]
            n=bound_mask(m,kind)
            if m.get(K+'mask')!=suffix or not n or any(k not in ctrl.inputs for k in keys):
                raise ValueError(m[LABEL]+' 缺少分区遮罩，请指定原图目录并重新接入')
            link=next(iter(n.inputs[0].links),None)
            if not link or link.from_node.type!='UVMAP' or link.from_node.uv_map!=uv:
                raise ValueError(m[LABEL]+' 的分区遮罩应连接 '+uv)
            if n.image.colorspace_settings.name!='Non-Color' or n.image.alpha_mode!='CHANNEL_PACKED':
                raise ValueError(m[LABEL]+' 的分区遮罩需要非彩色和通道打包')
    return len(slots)

def add_mask(b,kind,ob):
    if kind not in MASKS:return
    suffix,uv,keys=MASKS[kind]
    if not ob.data.uv_layers.get(uv):
        raise ValueError("缺少 "+uv+"，请用原始材质还原工程")
    im=mask_image(suffix)
    if not im:
        if b.m[SOURCE].get(K+'had_mask'):
            raise ValueError(GROUPS[kind]+' 需要原始分区遮罩，请指定原图目录 · '+suffix)
        return
    tex=b.node('TexImage','分区显隐 · '+uv);tex.image=im
    coord=b.node('UVMap','分区坐标');coord.uv_map=uv
    b.wire(coord.outputs[0],tex.inputs[0])
    split=b.node('SeparateColor','分区显隐')
    b.wire(tex.outputs[0],split.inputs[0])
    channels=list(zip(keys,[*list(split.outputs)[:3],tex.outputs[1]]))
    if kind in ('arm','tail'):
        # SS1 packs a blend of adjacent regions into RGBA. Resolve the jointly
        # disabled area exactly, including the antialiased transition pixels.
        total=visible=0.
        for k,out in channels:
            clean=b.math('SUBTRACT',out,.019,True)
            weight=b.mul(clean,clean)
            total=b.add(total,weight)
            visible=b.add(visible,b.mul(b.knob(k,1,0,1),weight))
        mask=b.math('DIVIDE',visible,b.math('MAXIMUM',total,1.e-7),True)
        b.m[K+'mask_mix']=2
    else:
        # Metal has a large unassigned area for shoes and permanent trim.
        largest=0.
        for k,out in channels:
            hide=b.math('SUBTRACT',1.,b.knob(k,1,0,1))
            largest=b.math('MAXIMUM',largest,b.mul(hide,out))
        mask=b.math('SUBTRACT',1.,largest,True)
    s=b.p.inputs['Alpha']
    b.wire(b.mul(upstream(s),mask),s)
    b.m[K+'mask']=suffix

def owner(o):
    if o and o.type=='ARMATURE':return o
    if o and o.type=='MESH':return o.find_armature()
    return None

def objects(c):
    r=owner(c.active_object)
    if r:
        return [o for o in c.scene.objects if o.type=='MESH' and owner(o)==r]
    if not c.active_object:return []
    return [o for o in (c.selected_objects if c.active_object in c.selected_objects[:] else [c.active_object]) if o.type=='MESH' and not owner(o)]

def bindings(c):
    found={}
    for o in objects(c):
        for slot in o.material_slots:
            m=slot.material
            if m and m not in found and m.get(ID) and m.get(SOURCE) and node_ctrl(m):
                found[m]=o
    order=list(GROUPS)
    return sorted(found,key=lambda m:(order.index(part_id(m)) if part_id(m) in order else 50,m[ID],m.name))

def slot_label(m,kind):
    if kind in GROUPS:return GROUPS[kind]
    if kind and kind.startswith('s1'):return list(S1.values())[int(kind[2:])]
    return (m.name.split(' · ')[-1] or m.name)[-24:]

def cleanup(m):
    if m and m.users==0:
        trees=[n.node_tree for n in m.node_tree.nodes if (n.get(CTRL) or n.name==S19_NODE) and n.node_tree] if m.node_tree else []
        bpy.data.materials.remove(m)
        for tree in trees:
            if tree.users==0:bpy.data.node_groups.remove(tree)

def connect(c,how='AUTO'):
    ob=c.active_object
    if not ob or ob.mode!='OBJECT':raise ValueError("请在物体模式选择衣装或骨架")
    if how=='BATCH' and not ob.select_get():raise ValueError("请先选中同一角色的衣装网格")
    if how=='ONE' and (ob.type!='MESH' or not ob.active_material):
        raise ValueError('请先选中一个带材质的网格')
    targets=objects(c) if how=='AUTO' else [ob] if how=='ONE' else [o for o in objects(c) if o in c.selected_objects[:]]
    doc=v3_profile(c) if how=='AUTO' else {}
    config=doc['materials'] if doc else mapped(c) if how=='AUTO' else {}
    bysrc={};skipped=0
    for o in targets:
        if not o.is_editable:continue
        for i,slot in enumerate(o.material_slots):
            if how=='ONE' and i!=o.active_material_index:continue
            m=slot.material
            if not m or m.get(ID):continue
            if doc and m.name not in config:continue
            if doc and m.get('zone') and m.node_tree and m.node_tree.nodes.get('分区R'):continue
            if how=='AUTO' and not native_kind(m) and not isinstance(config.get(m.name),dict):continue
            if how=='AUTO' and not native_kind(m) and not doc:
                spec=config[m.name]
                mask=spec.get('mask')
                if mask:
                    tex=m.node_tree.nodes.get(mask) if m.node_tree else None
                    if (not tex or tex.type!='TEX_IMAGE' or not tex.image or
                        spec.get('uv') and spec['uv'] not in o.data.uv_layers):
                        skipped+=1
                        continue
            if not principal(m):
                if doc:raise ValueError(m.name+' 没有可编辑的原理化 BSDF')
                skipped+=1;continue
            bysrc.setdefault((m,slot.link),[]).append((o,i))
    if not bysrc:
        if skipped:raise ValueError('请检查衣料的材质节点、遮罩图及 UV 层')
        raise ValueError("未找到可新接入的材质。已接入请直接调节，其他衣装请使用通用接入")
    pending=[];edits=[]
    existing={m[ID] for m in bindings(c)}
    try:
        for (src,link),items in bysrc.items():
            surface=bool(doc and config[src.name]['mode']=='surface')
            kind=native_kind(src) if how=='AUTO' and not surface else None
            if doc and not surface and not kind:raise ValueError('未知原生材质，请改用 surface · '+src.name)
            if kind in GROUPS:check_maps(src,kind,items)
            spec=config.get(src.name,{}) if not kind or doc else {}
            key=kind or ('mat:'+src.name)
            if key in existing:
                j=2
                while key+'#'+str(j) in existing:j+=1
                key+='#'+str(j)
            existing.add(key)
            m=src.copy()
            pending.append((m,items))
            m.use_fake_user=False
            m[ID]=key;m[SOURCE]=src;m[LINK]=link;m[LABEL]=str(spec.get('zone') or slot_label(src,kind));m[LOCK]=False
            m.name='洗练 · '+m[LABEL]
            b=Setup(m)
            if surface:
                v3_shader(b,spec,items)
                m[K+'surface']=True
            elif kind in GROUPS:
                b.known(kind);add_mask(b,kind,items[0][0])
            else:
                pick=c.window_manager.naw_image if how=='ONE' else spec.get('mask','')
                b.generic(pick if pick!='NONE' else '')
            b.finish(standard=not surface)
            if s19_active(doc) and src.name==S19_MAT:s19_shader(m,s19_v2(doc),s19_relief(doc))
            if kind=='arm' and items[0][0].data.shape_keys:
                key=items[0][0].data.shape_keys.key_blocks.get('肩袖蓬度 · SS1')
                if key:m[K+'shape']=key.value
        for m,items in pending:
            for o,i in items:
                s=o.material_slots[i]
                edits.append((o,i,s.link,s.material))
                s.link='OBJECT';s.material=m
    except Exception:
        for o,i,link,old in reversed(edits):
            slot=o.material_slots[i];slot.material=old;slot.link=link
        for m,items in pending:cleanup(m)
        raise
    c.window_manager.naw_part=pending[0][0].name
    return [m for m,items in pending],skipped

def detach(c,targets):
    edits=[]
    for o in objects(c):
        if not o.is_editable:continue
        for i,s in enumerate(o.material_slots):
            m=s.material
            if m in targets and m.get(SOURCE):
                edits.append((o,i,m))
    for m in targets:
        key=key_for(c,m)
        if key and K+'shape' in m:key.value=m[K+'shape']
        kind=part_id(m)
        if kind in GROUPS:
            src=m[SOURCE]
            # Retain the role on the source even after object/material renaming.
            if src.is_editable:
                src[K+'kind']=kind
                if kind in MASKS and m.get(K+'mask'):src[K+'had_mask']=True
            tex=bound_mask(m,kind)
            if tex:keep_mask(tex.image,MASKS[kind][0])
    for o,i,m in edits:
        slot=o.material_slots[i]
        if m.get(LINK)=='DATA' and o.data.materials[i]==m[SOURCE]:
            slot.material=None;slot.link='DATA'
        else:
            slot.material=m[SOURCE]
    for m in targets:cleanup(m)

def key_for(c,mat):
    if part_id(mat)!='arm':return None
    for o in objects(c):
        if o.data.shape_keys and any(s.material==mat for s in o.material_slots):
            return o.data.shape_keys.key_blocks.get('肩袖蓬度 · SS1')

def values(c,m,default=False):
    ui=node_ctrl(m)
    result={}
    for s in ui.inputs:
        if s.is_linked:continue
        a=s
        if default:
            a=next(v for v in ui.node_tree.interface.items_tree if v.item_type=='SOCKET' and v.in_out=='INPUT' and v.identifier==s.identifier)
        result[s.name]=list(a.default_value) if s.type=='RGBA' else a.default_value
    key=key_for(c,m)
    if key:result['肩袖蓬度']=float(m.get(K+'shape',.52)) if default else key.value
    return result

def apply_values(c,m,params):
    ui=node_ctrl(m)
    for k,v in params.items():
        if k=='肩袖蓬度':
            shape=key_for(c,m)
            if shape:shape.value=v
        else:
            sock=ui.inputs.get(k)
            if sock and not sock.is_linked:sock.default_value=v

def valid_input(sock,v):
    def real(x):
        return type(x) in (int,float) and abs(x)<1e5 and math.isfinite(x)
    if sock.type=='RGBA':
        if isinstance(v,list) and len(v)==4 and all(real(x) and 0<=x<=100 for x in v):return v
    elif real(v):
        if sock.type=='INT' and int(v)!=v:raise ValueError('图案编号必须是整数')
        lim=next(i for i in sock.node.node_tree.interface.items_tree if i.item_type=='SOCKET' and i.identifier==sock.identifier)
        if sock.type=='VALUE' and lim.min_value-1e-7<=v<=lim.max_value+1e-7:
            return min(lim.max_value,max(lim.min_value,float(v)))
        if sock.type=='INT' and lim.min_value<=v<=lim.max_value:return int(v)
    raise ValueError('方案中的数值无效 · '+sock.name)

def recipe_keys(mats):
    """Assign distinct JSON keys to copied material slots without changing library data."""
    taken={m[ID] for m in mats}
    seen=set()
    for m in mats:
        key=m[ID]
        if key in seen:
            base=part_id(m)
            i=2
            while base+'#'+str(i) in taken:i+=1
            key=base+'#'+str(i)
            taken.add(key)
        seen.add(key)
        yield m,key

def export_recipe(c,path):
    p=Path(bpy.path.abspath(path))
    if p.suffix.lower()!='.json':raise ValueError("只保存 .json 文件")
    if p.name.casefold()=='wardrobe.json':raise ValueError('wardrobe.json 用于衣装配置，请另选方案名')
    if v3_profile(c):
        _v3_write(p,_v3_encode(v3_snapshot(c)))
        return
    mats=bindings(c)
    if not mats:raise ValueError('请先选择已接入的衣装')
    body={'schema':SCHEMA,'parts':{key:values(c,m) for m,key in recipe_keys(mats)}}
    p.write_text(json.dumps(body,ensure_ascii=False,indent=2),encoding="utf8")

def import_recipe(c,path):
    p=Path(bpy.path.abspath(path))
    if p.stat().st_size>2097152:raise ValueError('请选择本插件保存的方案文件')
    data=json.loads(p.read_text(encoding='utf-8-sig'))
    if isinstance(data,dict):
        if data.get('schema')==V3_LOOK:return v3_restore(c,data)
        if data.get('schema')==V3_SCHEMA:
            raise ValueError('wardrobe.json 会随工程自动读取。这里请选择「保存方案」生成的外观文件')
        if data.get('schema')=='S19.Blender.NodeColors/1':return s19_legacy(c,data)
    if not isinstance(data,dict) or data.get('schema')!=SCHEMA or not isinstance(data.get('parts'),dict):
        raise ValueError('只接受本插件保存的衣装方案 JSON')
    updates=[]
    profile=v3_profile(c)
    for m,key in recipe_keys(bindings(c)):
        entry=data['parts'].get(key,data['parts'].get(part_id(m)))
        if m[LOCK] or not isinstance(entry,dict):continue
        out={};ui=node_ctrl(m)
        if m.get(K+'surface'):
            spec=profile.get('materials',{}).get(origin(m).name,{})
            for channel,label in spec.get('channels',{}).items():
                old_color='染色' if channel=='ALL' else channel+' 区'
                for old,new in [(old_color,'颜色'),('金属偏移','金属'),('粗糙偏移','粗糙'),('不透明倍率','不透明')]:
                    name=label+' · '+new
                    if old in entry and name in ui.inputs:
                        out[name]=valid_input(ui.inputs[name],entry[old])
        for k,v in entry.items():
            if k=='肩袖蓬度' and key_for(c,m):
                if type(v) not in (int,float) or not 0<=v<=1:raise ValueError('肩袖蓬度无效')
                out[k]=v
            elif k in ui.inputs and not ui.inputs[k].is_linked:
                out[k]=valid_input(ui.inputs[k],v)
        if out:updates.append((m,out))
    if not updates:raise ValueError('没有匹配的未锁定分区')
    for m,out in updates:apply_values(c,m,out)
    return len(updates)


# Local SS1 palette intervals, ordered by region. RGB endpoints are sRGB.
PALETTES={
    'metal':[
        '166:d7dde5 333:d7dde5 499:d7dde5 599:494b54 699:494b54 799:494b54 874:d0d7dd 949:482d2b 974:444752~383a3f 999:d9d9d4',
        '166:ebebeb 333:ebebeb 499:ebebeb 599:dddddd 699:dddddd 799:dddddd 874:ffdcce~f3e1b6 949:4f4f4f 974:818084~39383c 999:dddddd',
        '166:f2f2f2 333:f2f2f2 499:f2f2f2 599:e0e0e0 699:e0e0e0 799:e0e0e0 874:ffe1d5~faefda 949:413232~323741 974:262626 999:cfc6cb',
        '166:364680~3d3680 333:3d3680~366280 499:366280~364680 599:80353a 699:803e35 799:805a35 874:b79463~636bb7 949:7b2221~21647b 974:2b4560~522831 999:ad5962~ad5997',
    ],
    'dress':[
        '166:4a5b7b~4a4d7b 333:4a4d7b~3a5461 499:3a5461~4a5b7b 599:91bf9d~78b9ab 699:78b9ab~599bbe 799:599bbe~7ca0cc 874:ffeede~f1ead9 949:370606~061c37 974:383a40~2b2b2b 987:e6e5e3 999:db989d',
        '166:7d9bd1~7d7dd1 333:7d7dd1~7db9d1 499:7db9d1~7d9bd1 599:e7d0cc~e7dccc 699:e7d8cc~e7dccc 799:e7dccc~e7e0cc 874:f5aea6~e2b69d 949:f8cfcf~e5e5e5 974:3c4067~60484b 987:ebe2df 999:c59298',
        '166:7064d1~9864d1 333:9864d1~647dd1 499:647dd1~7064d1 599:db96a6~db9f96 699:db9f96~d6a082 799:d6a082~d6bb82 874:e27090~e29170 949:f3c4c6~ddeef3 974:2b3f65~54323d 987:9cd0e7 999:9ce7e4',
        '166:3c9fbe~3c85be 333:3c85be~3cbeb6 499:3cbeb6~3c9fbe 599:dbd0cd 699:d9ccbb 799:dbdabd 874:eeb678~e0ce99 949:e9e8e8~dfe5e7 974:406e82~8c5351 987:e5c59e 999:e5a296',
    ],
    'lace':[
        '166:acc0e6 333:acc0e6 499:acc0e6 599:acdbc7~9cd6d9 699:acdbd7~9cd6d9 799:9cd6d9~9cc8d9 874:ecc4bc~e9e3d4 949:2b2b2b 974:303132~303231 999:f2f2f2~f1e2d9',
        '166:93b8e6 333:93b8e6 499:93b8e6 599:d9b9bf~d9b9ba 699:d9b9ba~d9c2b9 799:d9c2b9~d4cbb9 874:ae84cc~e9ce97 949:733c3c~404d73 974:333940~2b2b2b 999:e6e6e6~d9cfbd',
        '166:a9c8e7 333:a9b9e7 499:99c9d1 599:e78496~e78485 699:e78485~d6845c 799:d6845c~d6915c 874:ec80d1~f8c87b 949:d13a46~6c8ce7 974:4d6bc0~d1688c 987:d6d6d6~db4141 999:db777e~f1f1f1',
        '166:93add9~9393d9 333:9393d9~8ebed1 499:8ebed1~93add9 599:c3dbcd~c3dbd3 699:c3dbd3~b1c5d1 799:b1c5d1~b1bfd1 874:9d83c5~eed19a 949:825157~5b6290 974:4e366a~364a6f 999:cbd7db',
        '166:548ed1 333:548ed1 499:548ed1 599:79e0b5~79e0d3 699:79e0d3~79bae0 799:79bae0~9ab8e7 874:cb90f1~f1b079 949:e2726e~61a3d4 974:3f7ac3~d16c72 987:c7d8e2~92c3d6 999:84d9c7~d7e3e5',
    ],
    'arm':[
        '166:e6e8ed 333:e6e8ed 499:e6e8ed 599:e2e2e2 699:e2e2e2 799:e2e2e2 874:eddeeb~e9d7ba 949:303030 974:353535 999:ededed',
        '166:8a94ad 333:8a94ad 499:8a94ad 599:d1c4c6 699:d1cac4 799:d1cec4 874:c881a5~e59982 949:37191a~192637 974:2c3359~332b30 999:e5e5e5',
        '166:cfdbe0 333:cfd5e0 499:cfdce0 599:e07b75 699:e08d75 799:e09a75 874:dd8dbb~f8dd99 949:cc6c67~d6d2c1 974:4d6b93~9c5069 999:e2d1d0~d4bbc5',
        '166:a5b1bf 333:a5b1bf 499:a5b1bf 599:cccccc 699:cccccc 799:cccccc 874:ecbce6~ecdfbc 949:544a4a~c8b8b8 974:303037~372f2f 999:d9d9d9',
        '166:81b2d1 333:819ed1 499:81cad1 599:e98b78 699:e9a878 799:e9c878 874:e7a39e~e7bd9e 949:d4617e~e5b760 974:6691c3~ee8f98 999:d7e6e7~c5d9d1',
    ],
    'tail':[
        '166:bfc9d9 333:bfc9d9 499:bfc9d9 599:cfb5a9 699:cfbda9 799:cfc5a9 874:d9868a~d6c28c 949:292727~112e4b 974:1f1f1f 999:ededed',
        '166:8a94ad 333:8a94ad 499:8a94ad 599:e0dada 699:e0dada 799:e0dfda 874:b487c0~e7bc97 949:eec9c9~adbad1 974:1b1d26~261e22 999:e5e5e5',
        '166:c5d1d6 333:c5d1d6 499:c5d1d6 599:d16a77 699:d16e6a 799:b7755e 874:dd768c~dda770 949:b24447~527cdd 974:4d6b93~9f596c 987:e2d2d3~e04042 999:e0868c~e5d9dd',
        '166:7f99b9 333:7f99b9 499:7f99b9 599:bdb8cc 699:bdb8cc 799:bdb8cc 874:baa2db~e5dcc1 949:95545c~5d72ab 974:51467b~3b5893 999:d9d9d9',
        '166:81b2d1 333:81b2d1 499:81b2d1 599:a1e0c7 699:94c8bc 799:a4d3db 874:ee9e91~e5a173 949:d16c6e~64c4d1 974:6691c3~ca7b84 987:cce1e2~9be2dd 999:89dbcf~cce2df',
    ],
    'sock':[
        '166:e6e6e6 333:e6e6e6 499:e6e6e6 599:d9d9d9 699:d9d9d9 799:d9d9d9 874:d3d6d6 949:352d2d 974:292929 999:ebebeb',
        '166:d9dff1 333:d9dff1 499:d9dff1 599:c5c5c5 699:c5c5c5 799:c5c5c5 874:e5e5e5 949:3f3434 974:373737 999:dddddd',
        '166:e6e6e6 333:e6e6e6 499:e6e6e6 599:e5e5e5 699:e5e5e5 799:e5e5e5 874:d6d6d6 949:a14a4a~48569c 974:4d4d4d 999:e0e0e0',
        '166:e6e6e6 333:e6e6e6 499:e6e6e6 599:d8dadd 699:c1c7d1 799:c1c7d1 874:ffd7d5~f1e09e 949:4b4040 974:4f4d57 999:c1c7d1',
    ],
    'trim':[
        '166:8996b0 333:8996b0 499:8996b0 599:e9e9e9 699:e9e9e9 799:e9e9e9 874:d9adce~bdc1d9 949:5e5555 974:535359 999:e9e9e9',
        '166:a5b9c3 333:a5b9c3 499:a5b9c3 599:b0afaf 699:b0afaf 799:b0afaf 874:c4b7c5~b7bfc5 949:7d3f3c 974:32263c 999:b0afaf',
        '166:dae5ed 333:dae5ed 499:dae5ed 599:cfcfcf 699:cfcfcf 799:cfcfcf 874:d690ab~b1b4cf 949:302c2c 974:63435b 999:cfcfcf',
        '166:e6e6e6 333:e6e6e6 499:e6e6e6 599:dbdbdb 699:dbdbdb 799:dbdbdb 874:dad3db~e9d7ba 949:302f2f 974:262626 999:cfcfcf',
    ],
}

PALETTE_KEYS={
    'dress':('深色','浅色','星屑','微光'),
    'lace':('深色','浅色','绣线','点缀','微光'),
    'arm':('深色','浅色','绣线','点缀','微光'),
    'tail':('深色','浅色','绣线','点缀','微光'),
    'metal':('银饰','镶边','宝石亮面','宝石暗面'),
    'trim':('包边','绣线','微光'),
    'sock':('袜身底色','花纹颜色'),
}
THEMES=[('0','海蓝',''),('167','藤紫',''),('334','青黛',''),('500','薄荷粉',''),('600','碧水',''),
        ('700','湖蓝',''),('810','粉霞',''),('876','绯夜',''),('955','墨蓝',''),('978','月白',''),('995','蔷薇','')]
SOCKS={'fine':'薄纱','dark':'黑丝','light':'白丝','net':'花袜','knee':'及膝','off':'隐藏'}
STYLES={'full':'长袖','short':'泡袖','bare':'仅袖','front':'前襟','long':'袖套','off':'隐藏'}
TAILS={'full':'长拖尾','mid':'中段','short':'短腰纱','off':'隐藏'}
EXTRA={'粗糙偏移','金属偏移','辉光倍率'}
def swatch(desc,num):
    start=0
    for segment in desc.split():
        stop,s=segment.split(':');stop=int(stop)
        if num<=stop:
            ends=s.split('~')
            if len(ends)==1:return linear(s)
            fac=(num-start)/max(stop-start,1)
            return tuple(a+(b-a)*fac for a,b in zip(linear(ends[0]),linear(ends[1])))
        start=stop+1
    raise ValueError('颜色范围为 0 至 999')

def palette(m,num):
    kind=part_id(m)
    if kind in PALETTES:
        tones=[swatch(v,num) for v in PALETTES[kind]]
        p=dict(zip(PALETTE_KEYS[kind],tones))
        if kind=='metal':p['宝石辉光']=tones[3]
        if kind=='sock':p['底纱浓度']=next(v for idx,v in [(500,.235),(800,.325),(875,.269),(950,.375),(975,.725),(1000,.279)] if num<idx)
        return p
    # Cross-outfit palette transfer. Normalize tint brightness to preserve baked highlights.
    generic=kind not in ('veil','crown')
    table=PALETTES['dress' if generic else 'arm']
    shades=[swatch(v,num) for v in table]
    def norm(col):
        peak=max(.01,max(col[:3]))
        return tuple(v/peak for v in col[:3])+(1.,)
    out={'染色':norm(shades[0 if generic else 1]),'去原色':.92,'染色量':1.,'明度':1.18 if generic else 1.}
    for i,k in enumerate('RGBA'):out[k+' 区']=norm(shades[i%len(shades)])
    if m.get(K+'surface'):
        for i,s in enumerate(x for x in node_ctrl(m).inputs if x.name.endswith(' · 颜色')):
            out[s.name]=norm(shades[i%len(shades)])
    return out

def style(m,tag):
    kind=part_id(m)
    if kind=='sock':
        if tag=='off':return {'不透明倍率':0.}
        # opacity, pattern opacity, body tile, trim tile, length, amount of body pattern
        a,b,i,j,h,t,base,l=(dict(
            fine=(.14,.25,1,1,1.,.25,'eadfdf','bba697'),
            dark=(.56,.36,2,3,1.,.35,'141322','251f31'),
            light=(.55,.4,1,2,1.,.52,'e5e9fa','ffffff'),
            net=(.28,.71,4,4,1.,1.,'37273b','130f1d'),
            knee=(.62,.36,3,2,.68,.47,'202232','675a78'))[tag])
        return {'不透明倍率':1.,'底纱浓度':a,'花纹浓度':b,'袜身图案':i,'袜口图案':j,'袜长':h,
                '袜身纹样':t,'袜口纹样':1.,'单层袜沿':1,'袜身底色':linear(base),'花纹颜色':linear(l),'袜口倾斜':0.,'纹样密度':1.}
    if not m.get(K+'mask'):raise ValueError('未载入分区遮罩，使用不透明倍率可控制整体')
    if kind=='arm':
        toggles,volume={'full':('1111',.65),'short':('1110',.505),'bare':('0011',.725),
                        'front':('1000',0.),'long':('0001',0.),'off':('0000',0.)}[tag]
        out={'肩袖蓬度':volume}
    elif kind=='tail':
        toggles={'full':'111','mid':'110','short':'100','off':'000'}[tag]
        out={}
    else:return {}
    out['不透明倍率']=0. if tag=='off' else 1.
    out.update({k:int(v) for k,v in zip(MASKS[kind][2],toggles)})
    return out

def roll(c,mats,num,rng=None):
    count=0
    for m in mats:
        if m[LOCK]:continue
        kind=part_id(m)
        vals=palette(m,num)
        if rng:
            if kind=='sock':
                vals.update({'袜身图案':rng.randint(1,4),'袜口图案':rng.randint(1,4),'单层袜沿':1,
                             '袜长':rng.choice([.68,.88,1.,1.]),'袜口倾斜':rng.uniform(-.035,.035),'不透明倍率':1.})
            if kind=='arm' and m.get(K+'mask'):vals.update(style(m,rng.choice(list(STYLES)[:-1])))
            if kind=='tail' and m.get(K+'mask'):vals.update(style(m,rng.choice(list(TAILS)[:-1])))
            if kind=='metal' and m.get(K+'mask'):vals.update({'胸前链饰':rng.randrange(2),'臂链':rng.randrange(2)})
            if kind in ('lace','arm','tail','trim'):
                vals['纹样密度']=rng.uniform(.78,1.42)
                vals['蕾丝图案' if kind=='trim' else '刺绣图案']=rng.randint(1,3 if kind=='trim' else 2)
        apply_values(c,m,vals);count+=1
    if not count:raise ValueError("请先解锁要调整的部件")
    return count


def selected(c,mats):
    match=next((m for m in mats if m.name==c.window_manager.naw_part),None)
    if match:return match
    a=getattr(c.active_object,'active_material',None)
    return a if a in mats else mats[0] if mats else None

def auto_redraw(c):
    for a in c.screen.areas if c.screen else ():
        if a.type=='VIEW_3D':a.tag_redraw()

class NAW_OT_action(bpy.types.Operator):
    bl_idname='naw.action'
    bl_label='衣装洗练'
    bl_options={'REGISTER','UNDO'}
    action:StringProperty(options={'HIDDEN'})
    value:StringProperty(options={'HIDDEN'})
    info:StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls,context,properties):
        return properties.info or '应用到当前角色'

    def execute(self,c):
        op=self.action;wm=c.window_manager;tag=self.value
        try:
            if op in {'AUTO','ONE','BATCH'}:
                if op=='AUTO' and wq_zones():
                    self.report({'INFO'},'已直接识别魏轻分区，无需复制材质')
                    return {'FINISHED'}
                new,skipped=connect(c,op)
                no_mask=[m[LABEL] for m in new if part_id(m) in MASKS and not m.get(K+'mask')]
                if no_mask:
                    self.report({'WARNING'},'未找到显隐遮罩 · '+'、'.join(no_mask)+'。可用预接入工程或指定原图目录')
                else:
                    self.report({'INFO'},'已接入 %d 组材质，跳过 %d 个不兼容槽位'%(len(new),skipped))
            elif op=='CHECK':
                count=check_bindings(c)
                if not count:raise ValueError('请选择已接入的角色')
                self.report({'INFO'},'已检查 %d 组材质的洗练连接及 SS1 贴图和 UV'%count)
            elif op=='PICK':
                wm.naw_part=tag
            elif op=='PREVIEW':
                c.space_data.shading.type='MATERIAL'
            else:
                mats=bindings(c)
                m=selected(c,mats)
                if not m:raise ValueError('请先选择已接入的角色网格')
                if op=='LOCK':m[LOCK]=not m[LOCK]
                elif op=='RESET':
                    if s19_v2(v3_profile(c)) and (tag=='ALL' or origin(m).name==S19_MAT):
                        if tag=='ALL' and not wm.naw_hold_cloth:s19_refine(c,'RESET',0)
                        if not wm.naw_hold_sock and not bpy.data.objects['body06'].active_material.get(LOCK):
                            s19_refine(c,'PRESET',1,1)
                        auto_redraw(c)
                        return {'FINISHED'}
                    for item in mats if tag=='ALL' else [m]:
                        if not item[LOCK]:apply_values(c,item,values(c,item,True))
                elif op=='STYLE' and not m[LOCK]:
                    apply_values(c,m,style(m,tag))
                elif op=='FLIP' and not m[LOCK]:
                    s=node_ctrl(m).inputs[tag]
                    if not s.is_linked and s.type=='INT':s.default_value=int(not s.default_value)
                elif op in {'PALETTE','RANDOM','NUMBER'}:
                    rng=None
                    if op=='RANDOM':
                        rng=random.Random()
                        num=rng.choice([0,167,334,500,600,700,800,875,950,975,988])
                        num=rng.randint(num,next(v-1 for v in (167,334,500,600,700,800,875,950,975,988,1000) if v>num))
                    else:num=int(wm.naw_palette) if op=='PALETTE' else wm.naw_color
                    if rng and s19_v2(v3_profile(c)):
                        s19_refine(c,'RANDOM')
                        auto_redraw(c)
                        return {'FINISHED'}
                    if rng and s19_active(v3_profile(c)):
                        s19_roll(c,num,int(rng.randrange(10)>0),True)
                    count=roll(c,mats,num,rng)
                    wm.naw_color=num
                    bounds=(0,167,334,500,600,700,800,875,950,975,988)
                    wm.naw_palette=THEMES[sum(num>=x for x in bounds)-1][0]
                    self.report({'INFO'},'色号 %03d · 已更新 %d 组，保留锁定分区'%(num,count))
                elif op in {'REMOVE','REMOVE_ALL'}:
                    detach(c,mats if op=='REMOVE_ALL' else [m])
                    wm.naw_part=''
            auto_redraw(c)
            return {'FINISHED'}
        except (RuntimeError,ReferenceError,AttributeError,ValueError,TypeError,KeyError,OSError,IndexError) as er:
            self.report({'ERROR'},str(er)[:160]);return {'CANCELLED'}

    def invoke(self,c,event):
        if self.action.startswith('REMOVE'):
            message='解除整套洗练并恢复原材质' if self.action=='REMOVE_ALL' else '解除此分区并恢复原材质'
            return c.window_manager.invoke_confirm(self,event,title=message,message='包含锁定部件。当前调色会被移除，建议先保存方案。')
        return self.execute(c)

class NAW_OT_save(bpy.types.Operator,ExportHelper):
    bl_idname="naw.save"
    bl_label="保存洗练方案"
    bl_description='将当前角色所有分区的材质参数和肩袖形态写入 JSON'
    filename_ext=".json"
    filter_glob:StringProperty(default="*.json",options={'HIDDEN'})
    def execute(self,c):
        try:
            export_recipe(c,self.filepath)
            self.report({'INFO'},'方案已保存')
            return {'FINISHED'}
        except (OSError,ValueError,TypeError,RuntimeError) as e:
            self.report({'ERROR'},str(e)[:160]);return {'CANCELLED'}

class NAW_OT_load(bpy.types.Operator,ImportHelper):
    bl_idname="naw.load"
    bl_label="载入洗练方案"
    bl_description='只修改同名、未锁定的分区。导入前先检查数据'
    bl_options={'UNDO'}
    filename_ext=".json"
    filter_glob:StringProperty(default="*.json",options={'HIDDEN'})
    def execute(self,c):
        try:
            count=import_recipe(c,self.filepath)
            auto_redraw(c)
            self.report({'INFO'},'已应用 %d 项方案数据'%count)
            return {'FINISHED'}
        except (OSError,ValueError,TypeError,KeyError,RuntimeError,OverflowError) as e:
            self.report({'ERROR'},str(e)[:160]);return {'CANCELLED'}

def button(layout,op,label,tag='',icon='NONE',tip='',on=False):
    cmd=layout.operator('naw.action',text=label,icon=icon,depress=on)
    cmd.action=op;cmd.value=tag;cmd.info=tip or label
    return cmd

def details(ui,wm,prop,name):
    opened=getattr(wm,prop)
    ui.prop(wm,prop,text=name,emboss=False,icon='TRIA_DOWN' if opened else 'TRIA_RIGHT')
    return opened

def item(ui,s):
    if s.type=='INT' and s.name!='单层袜沿':
        ui.prop(s,'default_value',text=s.name)
    elif s.type=='RGBA':
        row=ui.split(factor=.4)
        row.label(text=s.name)
        row.prop(s,'default_value',text='')
    else:
        ui.prop(s,'default_value',text=s.name,slider=True)

def active_sources(wm,c):
    ob=c.active_object if c else None
    m=getattr(ob,'active_material',None)
    rows=[('NONE','整张材质','保留原有明暗，不分遮罩区域',0)]
    if m and m.node_tree and not m.get(ID):
        for i,n in enumerate(m.node_tree.nodes):
            if n.type=='TEX_IMAGE' and n.image:
                rows.append((n.name,n.label or n.image.name,n.image.name,i+1))
    # Blender keeps borrowed pointers to enum strings.
    return [tuple(_strings.setdefault(s,s) if type(s)==str else s for s in row) for row in rows]
_strings={}


# Only read declarative data. Never run a script supplied by a model.
from functools import lru_cache
WQ='ch_f_ming_weiqing_lv_ss1'

@lru_cache(maxsize=8)
def _profile_text(raw):
    data=json.loads(raw)
    if not isinstance(data,dict) or data.get('schema')!='Naraka.WardrobeProfile/2':
        return {}
    if not isinstance(data.get('asset'),str) or not isinstance(data.get('materials'),dict):
        return {}
    materials={}
    for name,spec in data['materials'].items():
        if not name or not isinstance(spec,dict) or spec.get('mode')=='native':
            continue
        if not all(isinstance(spec.get(k,''),str) for k in ('zone','mask','uv')):
            continue
        if spec.get('mode')=='pm-candidate' and not spec.get('mask'):
            continue
        materials[name]=spec
    return dict(asset=data['asset'],materials=materials)

@lru_cache(maxsize=8)
def _profile_file(path,mtime,size):
    return _profile_text(path.read_text('utf-8-sig'))

def wardrobe_profile():
    try:
        cached=bpy.data.texts.get('wardrobe.json')
        if cached:
            raw=cached.as_string()
            return _profile_text(raw) if len(raw)<=2000000 else {}
        if bpy.data.filepath:
            path=Path(bpy.data.filepath).with_name('wardrobe.json')
            stat=path.stat()
            if stat.st_size<=2000000 and path.is_file():
                return _profile_file(path,stat.st_mtime_ns,stat.st_size)
    except (OSError,ValueError,RecursionError):
        pass
    return {}

def wq_parts():
    c=bpy.context
    rig=owner(c.active_object)
    if not rig or not (rig.name.lower().split('.')[0]==WQ or rig.get('naraka_asset')==WQ):return {}
    if not all(bpy.data.texts.get(k) for k in ('SS1_Default.json','SS1_Palettes.json')):return {}
    parts={}
    for ob in objects(c):
        mat=ob.active_material
        if (ob.get('piece') and mat and isinstance(mat.get('zone'),str) and mat['zone']
            and mat.node_tree and mat.node_tree.nodes.get('分区R')):
            parts[ob.name]=ob
    return parts

def wq_zones():
    z={}
    for o in wq_parts().values():
        m=o.active_material
        z.setdefault(m['zone'],{})[m.name]=m
    return z

def has_style(o):
    return o.get('style_key') and o.data.shape_keys and o.data.shape_keys.key_blocks.get(o['style_key'])

def mapped(c):
    try:profile3=v3_profile(c)
    except V3_ERRORS:return {}
    if profile3:return {k:m for k,m in profile3['materials'].items() if m['mode']=='surface'}
    rig=owner(c.active_object)
    if not rig:return {}
    profile=wardrobe_profile()
    asset=profile.get('asset')
    if not asset or not rig or asset not in (rig.get('naraka_asset'),rig.name.split('.')[0]):return {}
    return profile['materials']

def wq_inputs(m):
    for n in m.node_tree.nodes:
        if n.type=='RGB' and n.name in ('分区R','分区G','分区B','分区A'):
            yield n.name,n.outputs[0]
        if n.name=='原样花纹' and n.type=='MIX_RGB':
            yield n.name,n.inputs[0]
        if n.name=='透明度' and n.type=='MATH':
            yield n.name,n.inputs[1]
        if n.name=='区域明度' and n.type=='VECT_MATH' and n.inputs.get('Scale'):
            yield n.name,n.inputs['Scale']
        if n.label=='金属反光' and n.type=='MATH':
            yield '金属强度',n.inputs[1]

def _wq_values(mat):
    return {name:list(s.default_value) if s.type=='RGBA' else s.default_value
            for name,s in wq_inputs(mat)}

def wq_state(*,detailed=False):
    parts=wq_parts()
    groups=wq_zones()
    colors={k:_wq_values(next(iter(ms.values()))) for k,ms in groups.items()}
    data=dict(shapes={k:has_style(o).value for k,o in parts.items() if has_style(o)},
              zones=colors,
              visible={k:not o.hide_render for k,o in parts.items()},
              locks={k:any(m.get('锁定') for m in ms.values()) for k,ms in groups.items()})
    if not detailed:return data
    # Keep individual changes even when a user did not synchronize a whole zone.
    overrides={}
    for k,ms in groups.items():
        for m in ms.values():
            detail=_wq_values(m)
            if detail!=colors[k]:overrides[m.name]=detail
    if overrides:data['materials']=overrides
    return data

def wq_defaults():
    data=json.loads(bpy.data.texts['SS1_Default.json'].as_string())
    # v01 stored the bodice's metallic value for all three outer dress materials.
    outer=data.get('zones',{}).get('外层裙子',{})
    if 'materials' not in data and abs(outer.get('金属强度',0)-.32)<1e-5:
        data['materials']={name:{**outer,'金属强度':.12} for name in
                           ('外层裙子 · cloth04_cb','外层裙子 · cloth01_cb','鳞锦 · 前裙')}
    return data

def wq_show(o,v):
    o.hide_render=not v
    if o.name in bpy.context.view_layer.objects:o.hide_set(not v)

def wq_apply(data,unlock=False):
    # Validate every applicable value before writing, including shape keys.
    if not isinstance(data,dict) or not all(isinstance(data.get(k,{}),dict)
            for k in ('zones','shapes','locks','visible','materials')):
        raise ValueError('方案分区格式不正确')
    groups=wq_zones()
    parts=wq_parts()
    locked=set() if unlock else {k for k,ms in groups.items() if any(m.get('锁定') for m in ms.values())}
    edits=[]
    toggles=[]
    locks=[]
    def num(v):
        return type(v) in (float,int) and abs(v)<100000 and math.isfinite(v)
    for k,ms in groups.items():
        if k in locked:continue
        for m in ms.values():
            entries=data.get('materials',{}).get(m.name,data.get('zones',{}).get(k,{}))
            if not isinstance(entries,dict):raise ValueError('方案分区格式不正确 · '+k)
            for key,s in wq_inputs(m):
                if key not in entries:continue
                v=entries[key]
                if s.type=='RGBA':
                    if not (isinstance(v,list) and len(v)==4 and all(num(i) and 0<=i<=100 for i in v)):
                        raise ValueError('无效颜色 · '+k+' '+key)
                elif not num(v):raise ValueError('无效数值 · '+k+' '+key)
                edits.append((s,'default_value',v))
        if k in data.get('locks',{}):
            v=data['locks'][k]
            if type(v)!=bool:raise ValueError('锁定值无效 · '+k)
            locks.append((ms,v))
    for k,o in parts.items():
        if o.active_material['zone'] in locked:continue
        shape=has_style(o)
        if shape and k in data.get('shapes',{}):
            v=data['shapes'][k]
            if not num(v) or not shape.slider_min<=v<=shape.slider_max:raise ValueError('款式值无效 · '+k)
            edits.append((shape,'value',v))
        if k in data.get('visible',{}):
            v=data['visible'][k]
            if type(v)!=bool:raise ValueError('分件显隐值无效 · '+k)
            toggles.append((o,v))
    for target,prop,value in edits:setattr(target,prop,value)
    for obj,value in toggles:wq_show(obj,value)
    for ms,value in locks:
        for m in ms.values():m['锁定']=value

def wq_randomize(seed=None):
    rng=random.Random(seed)
    palettes=json.loads(bpy.data.texts['SS1_Palettes.json'].as_string())
    tones={}
    for zone,ms in wq_zones().items():
        if any(m.get('锁定') for m in ms.values()):continue
        pal=palettes['内衣' if zone=='腿衣' else zone]
        j=rng.randrange(len(pal[0]))
        tones[zone]={}
        for name,s in wq_inputs(next(iter(ms.values()))):
            if name.startswith('分区'):
                colors=pal['RGBA'.index(name[-1])]
                tones[zone][name]=[((v/255+.055)/1.055)**2.4 for v in colors[j%len(colors)]]+[1.]
    wq_apply({'zones':tones})

def wq_file():
 if not bpy.data.filepath:raise ValueError('请先另存 Blender 工程')
 name=bpy.context.window_manager.naw_filename
 if not name or any(c in name for c in '/\\:*?"<>|.') or len(name)>64:raise ValueError('方案名仅用文字和数字')
 return Path(bpy.path.abspath('//'))/'presets'/(name+'.json')
def wq_write():
 p=wq_file();p.parent.mkdir(exist_ok=True)
 with p.open('x',encoding='utf8') as f:json.dump(wq_state(detailed=True),f,ensure_ascii=False,indent=1)
def wq_mask(row):
 for o in wq_parts().values():
  if len(o.get('SS1_mask',''))>=row and not o.active_material.get('锁定'):wq_show(o,o['SS1_mask'][row-1]=='1')
def wq_read():
 if wq_file().stat().st_size>2097152:raise ValueError('方案文件过大')
 data=json.loads(wq_file().read_text('utf-8-sig'))
 if not isinstance(data,dict):raise ValueError('无效方案')
 if data.get('schema')=='Naraka.Wardrobe/1':
  zones1={}
  for k,name,cols in [('metal','铠甲','银饰 镶边 宝石亮面 宝石暗面'),('dress','外层裙子','深色 浅色 星屑 微光'),('lace','内衣','深色 浅色 点缀 绣线'),('tail','尾巴','深色 浅色 点缀 绣线'),('sock','腿衣','袜身底色 花纹颜色')]:
   old=data['parts'].get(k,{})
   zones1[name]={'分区'+c:old[n] for c,n in zip('RGBA',cols.split()) if n in old and isinstance(old[n],list) and len(old[n])==4}
  data={'zones':{k:v for k,v in zones1.items() if v}}
 if not set(data.get('zones',{})).intersection(wq_zones()):raise ValueError('不是当前款式的配色方案')
 wq_apply(data)

class NAW_OT_zone(bpy.types.Operator):
    bl_idname='naw.zone'
    bl_label='分区与款式'
    bl_options={'REGISTER','UNDO'}
    action:StringProperty()
    tag:StringProperty()
    def execute(self,c):
        wm=c.window_manager
        z=wq_zones()
        if not z:return {'CANCELLED'}
        active=getattr(c.active_object,'active_material',None)
        current=active.get('zone') if active else None
        key=wm.naw_zone if wm.naw_zone in z else current if current in z else next(iter(z))
        ms=z[key]
        op=self.action
        try:
            if op=='pick':wm.naw_zone=self.tag
            elif op=='mask':wq_mask(wm.naw_mask)
            elif op=='reset':wq_apply(wq_defaults())
            elif op=='random':wq_randomize()
            elif op=='load':wq_read()
            elif op=='save':wq_write()
            elif op=='lock':
                value=not any(m.get('锁定') for m in ms.values())
                for m in ms.values():m['锁定']=value
            elif op=='toggle':
                ob=wq_parts()[self.tag]
                if ob.active_material.name in ms and not ob.active_material.get('锁定'):wq_show(ob,ob.hide_render)
            elif op=='sync':
                m=getattr(c.active_object,'active_material',None)
                if not m or m.name not in ms:m=next(iter(ms.values()))
                wq_apply({'zones':{key:_wq_values(m)}})
            auto_redraw(c)
            if op in ('save','load'):self.report({'INFO'},str(wq_file()))
        except Exception as e:
            self.report({'ERROR'},str(e))
            return {'CANCELLED'}
        return {'FINISHED'}

def zone_panel(ui,c,z):
    wm=c.window_manager
    def btn(row,op,label,tag='',on=False):
        b=row.operator('naw.zone',text=label,depress=on)
        b.action=op;b.tag=tag
    active=getattr(c.active_object,'active_material',None)
    current=active.get('zone') if active else None
    key=wm.naw_zone if wm.naw_zone in z else current if current in z else next(iter(z))
    ms=z[key]
    ui.label(text='魏轻 · 北辰 SS1   /   已识别 %d 区'%len(z),icon='CHECKMARK')
    row=ui.row(align=True)
    btn(row,'random','随机原表颜色');btn(row,'reset','复位未锁区域')
    grid=ui.grid_flow(columns=2,even_columns=True,align=True,row_major=True)
    for k in z:btn(grid,'pick',k,k,k==key)
    box=ui.box()
    m=getattr(c.active_object,'active_material',None)
    if not m or m.name not in ms:m=next(iter(ms.values()))
    locked=any(x.get('锁定') for x in ms.values())
    row=box.row();row.label(text=key);btn(row,'lock','解锁' if locked else '锁定')
    col=box.column();col.enabled=not locked
    col.label(text=m.name)
    for name,s in wq_inputs(m):col.prop(s,'default_value',text=name)
    if len(ms)>1:btn(col,'sync','应用到本区同款材质')
    parts=[o for o in wq_parts().values() if o.active_material.name in ms]
    for o in parts:
        if has_style(o):col.prop(has_style(o),'value',text=o['style_key'],slider=True)
    if details(col,wm,'naw_pieces','分件显隐 · %d 件'%len(parts)):
        for o in parts:btn(col,'toggle',('显示 ' if o.hide_render else '隐藏 ')+o.name,o.name)
    if any(o.get('SS1_mask') for o in wq_parts().values()):
        row=ui.row();row.prop(wm,'naw_mask',text='甲片表');btn(row,'mask','试穿')
    else:
        ui.label(text='当前网格未分离甲片，保留分区调色',icon='INFO')
    ui.prop(wm,'naw_filename',text='方案')
    row=ui.row(align=True);btn(row,'save','另存新方案');btn(row,'load','读取')


# Wardrobe profile 3. No code, RNA paths, expressions or drivers in a profile.
from datetime import datetime
import os
import tempfile
from bpy.props import FloatProperty

V3_SCHEMA='Naraka.WardrobeProfile/3'
V3_LOOK='Naraka.WardrobeLook/3'
V3_SIZE=2_000_000
V3_ERRORS=(OSError,ValueError,KeyError,RuntimeError,TypeError,OverflowError,RecursionError,ReferenceError)

def _v3_require(ok,msg):
    if not ok:raise ValueError(msg)

def _v3_string(x):
    return isinstance(x,str) and 0<len(x)<=200 and bool(x.strip()) and not any(ord(k)<32 for k in x)

def _v3_number(x):
    return type(x) in (float,int) and abs(x)<1e6 and math.isfinite(x)

def _v3_list(items,limit,msg):
    _v3_require(isinstance(items,list) and 0<len(items)<=limit,msg)
    return items

def _v3_targets(entries,with_value):
    for t in _v3_list(entries,16384,'需要有效的目标数组'):
        _v3_require(isinstance(t,dict) and t.get('kind') in ('visibility','shape','input'),'控件目标类型无效')
        kind=t['kind']
        if kind=='input':
            _v3_require(_v3_string(t.get('material')) and _v3_string(t.get('socket')),'需要材质及输入名称')
        elif kind=='visibility' and 'objects' in t:
            _v3_require('object' not in t and all(map(_v3_string,_v3_list(t['objects'],2048,'缺少对象列表'))),'对象列表无效')
        else:
            _v3_require(_v3_string(t.get('object')) and (kind!='shape' or _v3_string(t.get('key'))),'缺少对象或形态键')
        if with_value:
            v=t.get('value')
            _v3_require((type(v)==bool if kind=='visibility' else _v3_number(v) or
                (kind=='input' and isinstance(v,list) and len(v)==4 and all(_v3_number(x) for x in v))),
                '无效的控件选项值')

def v3_validate(data,asset=None):
    _v3_require(isinstance(data,dict) and data.get('schema')==V3_SCHEMA,'需要 Naraka.WardrobeProfile/3')
    _v3_require(_v3_string(data.get('asset')) and (not asset or data['asset']==asset),'配置与当前资源编号不同')
    materials=data.get('materials')
    _v3_require(isinstance(materials,dict) and len(materials)<=512,'材质表无效')
    for name,m in materials.items():
        _v3_require(_v3_string(name) and isinstance(m,dict) and _v3_string(m.get('zone',name)),'材质名称或分区无效')
        _v3_require(m.get('mode') in ('surface','native'),'未知的材质模式 · '+name)
        if m['mode']=='native':continue
        for k in ('mask','uv'):
            if k in m:_v3_require(isinstance(m[k],str) and len(m[k])<=200,'遮罩与 UV 必须为名称')
        ch=m.get('channels')
        _v3_require(isinstance(ch,dict) and 0<len(ch)<=4 and all(_v3_string(v) for v in ch.values())
            and len(set(ch.values()))==len(ch) and (set(ch)<=set('RGBA') if m.get('mask') else set(ch)=={'ALL'}),
            '请指定遮罩与分区名，整件使用 ALL · '+name)
        props=m.get('properties',[])
        _v3_require(isinstance(props,list) and all(x in ('metallic','roughness','opacity','emission') for x in props),
            '未知材质属性 · '+name)
    controls=data.get('controls',[])
    _v3_require(isinstance(controls,list) and len(controls)<=2048,'控件数组无效')
    ids=set()
    for d in controls:
        _v3_require(isinstance(d,dict) and all(_v3_string(d.get(k)) for k in ('id','label')) and
                    _v3_string(d.get('group','款式')) and d['id'] not in ids,'控件 ID 重复、为空或缺少标签')
        ids.add(d['id'])
        typ=d.get('type')
        if typ in ('buttons','select'):
            for opt in _v3_list(d.get('options'),256,'缺少可选款式'):
                _v3_require(isinstance(opt,dict) and _v3_string(opt.get('label')),'选项缺少名称')
                _v3_targets(opt.get('values'),True)
        elif typ in ('toggle','slider','color'):
            _v3_targets(d.get('targets'),False)
            valid={'toggle':('visibility','input'),'slider':('shape','input'),'color':('input',)}[typ]
            _v3_require(all(t['kind'] in valid for t in d['targets']),'控件与目标不兼容 · '+d['label'])
            if typ=='slider':
                low,high=d.get('min',0),d.get('max',1)
                _v3_require(_v3_number(low) and _v3_number(high) and low<high,'滑块上下限无效')
            if typ=='color':_v3_require(len(d['targets'])==1 and d['targets'][0]['kind']=='input','颜色仅支持单个材质输入')
        else:raise ValueError('未知控件类型 · '+d['label'])
    return data

def _v3_nodup(pairs):
    out={}
    for k,v in pairs:
        if k in out:raise ValueError('配置存在重复字段 · '+k)
        out[k]=v
    return out

@lru_cache(maxsize=8)
def _v3_decode(raw):
    _v3_require(len(raw.encode('utf8'))<=V3_SIZE,'配置超过 2 MB')
    data=json.loads(raw,object_pairs_hook=_v3_nodup)
    if isinstance(data,dict) and data.get('schema')==V3_SCHEMA:return v3_validate(data)
    return {}

@lru_cache(maxsize=8)
def _v3_disk(path,mtime,size):
    _v3_require(size<=V3_SIZE,'配置超过 2 MB')
    return _v3_decode(path.read_text('utf-8-sig'))

def _v3_active(c):
    rig=owner(c.active_object)
    if not rig:return ''
    return v3_asset([rig])

def _v3_read(c):
    asset=_v3_active(c)
    if not asset:return {},''
    mismatch=''
    if bpy.data.filepath:
        path=Path(bpy.data.filepath).with_name('wardrobe.json')
        if path.is_file():
            stat=path.stat()
            doc=_v3_disk(path,stat.st_mtime_ns,stat.st_size)
            if doc and doc['asset']==asset:return doc,'外置'
            if doc:mismatch='外置编号不符'
    text=bpy.data.texts.get('wardrobe.json')
    if text:
        doc=_v3_decode(text.as_string())
        if doc and doc['asset']==asset:return doc,'内嵌' + (' · '+mismatch if mismatch else '')
        if doc:mismatch='配置编号与骨架不符'
    return {},mismatch

def v3_profile(c):
    return _v3_read(c)[0]

def _v3_encode(data):
    raw=json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)
    if len(raw.encode('utf8'))>V3_SIZE:raw=json.dumps(data,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    _v3_require(len(raw.encode('utf8'))<=V3_SIZE,'配置超过 2 MB')
    return raw

def _v3_write(path,raw):
    path=Path(path)
    _v3_require(path.suffix.lower()=='.json' and not path.is_symlink(),'请选择普通 JSON 文件')
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False,mode='w',encoding='utf8') as f:
        temp=Path(f.name)
        f.write(raw)
    try:
        if path.exists():
            old=path.read_bytes()
            if old==raw.encode('utf8'):return
            backup=path.with_name(path.stem+'.'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.bak.json')
            with backup.open('xb') as out:out.write(old)
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)

def _v3_embed(raw):
    text=bpy.data.texts.get('wardrobe.json')
    if text:
        if text.as_string()==raw:return
        _v3_require(text.is_editable,'内嵌文本是只读的')
        archive=bpy.data.texts.new('wardrobe.backup.json')
        archive.write(text.as_string())
    else:text=bpy.data.texts.new('wardrobe.json')
    text.from_string(raw)

def v3_build(c,selected=False):
    rig=owner(c.active_object)
    _v3_require(rig and bpy.data.filepath,'请选择绑定服装并先将工程另存到独立目录')
    doc,_=_v3_read(c)
    asset=_v3_active(c)
    folder=Path(bpy.data.filepath).parent
    path=folder/'wardrobe.json'
    if path.exists():
        _v3_require(not path.is_symlink() and path.stat().st_size<=V3_SIZE,'请选择 2 MB 以内的普通配置文件')
        existing=json.loads(path.read_text('utf-8-sig'))
        _v3_require(isinstance(existing,dict) and existing.get('asset')==asset and
                    existing.get('schema') in (V3_SCHEMA,'Naraka.WardrobeProfile/2'),
                    '目录下已有其他配置，请先另存到独立目录')
        if not doc:doc=existing
    if not doc:
        previous=wardrobe_profile()
        if previous.get('asset')==asset:doc=dict(previous,schema='Naraka.WardrobeProfile/2')
    meshes=objects(c)
    if selected:
        meshes=[o for o in meshes if o.select_get()]
        _v3_require(meshes,'请先选中要追加的衣装网格')
    new=v3_generate([rig,*meshes],asset,previous=doc or None,selected=selected)
    raw=_v3_encode(v3_validate(new,asset))
    _v3_require(not bpy.data.texts.get('wardrobe.json') or bpy.data.texts['wardrobe.json'].is_editable,'内嵌文本是只读的')
    _v3_write(path,raw)
    _v3_embed(raw)
    _v3_disk.cache_clear()
    return len(new['materials']),len(new.get('controls',[]))



def _v3_mask_sample(b, mask, uv, items, alpha):
    """Use the original sampler if possible. Never edit a shared image or UV link."""
    tex = b.t.nodes.get(mask)
    if not tex or tex.type != 'TEX_IMAGE' or not tex.image:
        raise ValueError('缺少洗练遮罩节点 · ' + mask)
    image = tex.image
    if not image.size[0]:
        raise ValueError('无法读取遮罩 · ' + image.name)
    if image.colorspace_settings.name not in {'Non-Color', 'Raw'}:
        raise ValueError('洗练遮罩须使用非彩色数据 · ' + image.name)
    if alpha and image.alpha_mode != 'CHANNEL_PACKED':
        raise ValueError('使用 A 区须将遮罩设为通道打包 · ' + image.name)
    if not uv:
        return tex
    for obj, _ in items:
        if not obj.data.uv_layers.get(uv):
            raise ValueError(obj.name + ' 缺少遮罩坐标 · ' + uv)
    vec = tex.inputs[0]
    source = vec.links[0].from_node if vec.is_linked else None
    transform = None
    # The workbench can attach a Unity scale/offset after its UV map.
    if source and source.type == 'VECT_MATH' and source.operation == 'MULTIPLY_ADD':
        transform = source
        vec = source.inputs[0]
        source = vec.links[0].from_node if vec.is_linked else None
    if source:
        if source.type == 'UVMAP' and source.uv_map == uv:
            return tex
        if source.type != 'UVMAP' and not (source.type == 'TEX_COORD' and vec.links[0].from_socket.name == 'UV'):
            raise ValueError(mask + ' 的坐标链含自定义变换。请留空 uv 沿用原坐标，或提供独立遮罩节点')
    sampler = b.node('TexImage', '洗练遮罩 · ' + uv)
    sampler.image = image
    sampler.extension = tex.extension
    sampler.interpolation = tex.interpolation
    sampler.projection = tex.projection
    sampler.projection_blend = tex.projection_blend
    coord = b.node('UVMap', '洗练坐标 · ' + uv)
    coord.uv_map = uv
    vector = coord.outputs[0]
    if transform:
        copy = b.node('VectorMath', '洗练 · 保留遮罩缩放与偏移')
        copy.operation = 'MULTIPLY_ADD'
        b.wire(vector, copy.inputs[0])
        for i in (1, 2):
            b.wire(upstream(transform.inputs[i]), copy.inputs[i])
        vector = copy.outputs[0]
    b.wire(vector, sampler.inputs[0])
    return sampler


def v3_shader(b, spec, items):
    """Build the regional controls on a material copy. Call b.finish(standard=False) next."""
    mask, uv = spec.get('mask', ''), spec.get('uv', '')
    if not isinstance(mask, str) or not isinstance(uv, str):
        raise ValueError('洗练 mask 和 uv 应为节点名与坐标层名')
    channels = spec.get('channels', {k: k + ' 区' for k in 'RGB'} if mask else {'ALL': '底色'})
    allowed = {'R', 'G', 'B', 'A'} if mask else {'ALL'}
    if not isinstance(channels, dict) or not channels or not set(channels) <= allowed:
        raise ValueError('有遮罩时请选择 R、G、B、A 中的分区，无遮罩时请用 ALL')
    labels = list(channels.values())
    if any(not isinstance(v, str) or not v.strip() or not v.isprintable() or
           len((v + ' · 不透明').encode('utf-8')) > 63 for v in labels) or len(set(labels)) != len(labels):
        raise ValueError('每个分区须有独立、非空且较短的名称')
    available = ('metallic', 'roughness', 'opacity', 'emission')
    props = spec.get('properties', list(available))
    if not isinstance(props, list) or any(k not in available for k in props):
        raise ValueError('properties 仅支持 metallic、roughness、opacity 和 emission')
    p = b.p.inputs
    fabric=mask and spec.get('fabric')==S19_FABRIC and spec.get('refs') and origin(b.m).name==spec.get('zone')
    if mask:
        tex = s19_decal(b) if fabric and spec['group']==3 else _v3_mask_sample(b, mask, uv, items, 'A' in channels)
        planes = {'A': tex.outputs[1]}
        if set(channels) != {'A'}:
            split = b.node('SeparateColor', '洗练 · 原始 RGB')
            b.wire(tex.outputs[0], split.inputs[0])
            planes.update(zip('RGB', list(split.outputs)[:3]))
        weights = [b.mul(planes[k], 1., True) for k in channels]
        total = weights[0]
        for w in weights[1:]:
            total = b.add(total, w)
        # Neutral coverage for unpainted pixels, proportional weights for overlaps.
        # An opaque, unconfigured alpha must not wash out the RGB regions.
        if len(weights) > 1:
            denom = b.math('MAXIMUM', 1., total)
            weights = [b.math('DIVIDE', w, denom) for w in weights]
        dye = b.mix(b.mul(total, 1., True), WHITE, (0., 0., 0., 1.))
    else:
        weights = [1.]
    metal = upstream(p['Metallic'])
    rough = upstream(p['Roughness'])
    base = upstream(p['Base Color'])
    if fabric:mode,metal,rough,base=s19_weave(b,spec,channels,weights,planes,p)
    opacity = 1.
    glow = upstream(p['Emission Color'])
    power = upstream(p['Emission Strength'])
    for label, w in zip(labels, weights):
        prefix = label + ' · '
        color = b.knob(prefix + '颜色', WHITE)
        dye = b.mix(w, dye, color, 'ADD') if mask else color
        if 'metallic' in props:
            metal = b.add(metal, b.mul(w, b.knob(prefix + '金属', 0., -1., 1.)))
        if 'roughness' in props:
            rough = b.add(rough, b.mul(w, b.knob(prefix + '粗糙', 0., -1., 1.)))
        if 'opacity' in props:
            opacity = b.add(opacity, b.mul(w, b.add(b.knob(prefix + '不透明', 1., 0., 3.), -1.)))
        if 'emission' in props:
            # Preserve the old radiance, including any texture driving strength.
            # With zero old strength and a black source, an added glow still works.
            extra = b.mul(w, b.knob(prefix + '发光', 0., 0., 10.))
            power = b.add(power, extra)
            ratio = b.math('DIVIDE', extra, b.math('MAXIMUM', power, 1.e-8))
            glow = b.mix(ratio, glow, b.knob(prefix + '发光色', WHITE))
    if fabric:
        # Keep minimum lobe width for roughness, avoid pure black mirror shading.
        metal=b.math('MINIMUM',metal,b.add(1.,b.mul(-.105,mode)))
        rough=b.math('MAXIMUM',rough,b.mul(.225,mode))
        rough=b.add(rough,b.mul(mode,b.mul(.16,b.math('SUBTRACT',.5,rough))))
        if spec.get('relief'):
            metal,rough,base,opacity=s19_finish_surface(b,spec,channels,weights,planes,p,mode,metal,rough,base,opacity)
    b.wire(b.mix(1., base, dye, 'MULTIPLY'), p['Base Color'])
    if 'metallic' in props:
        b.wire(b.mul(metal, 1., True), p['Metallic'])
    if 'roughness' in props:
        b.wire(b.mul(rough, 1., True), p['Roughness'])
    if 'opacity' in props:
        b.wire(b.mul(upstream(p['Alpha']), opacity, True), p['Alpha'])
    if 'emission' in props:
        b.wire(glow, p['Emission Color'])
        b.wire(power, p['Emission Strength'])



# Shared by the Blender panel and the workbench's isolated export process.
import hashlib as _gen_hash
import re as _gen_re


def v3_asset(objects, fallback=''):
    """Resolve the owner of the selected meshes, without renaming user rigs."""
    objects = list(objects)
    rigs = {owner(o) for o in objects} - {None}
    if len(rigs) > 1:
        raise ValueError('请只选择一套骨架的衣装')
    rig = next(iter(rigs), None)
    if rig:
        tag = rig.get('naraka_asset')
        if isinstance(tag, str) and tag.strip():
            return tag.strip()
        name = _gen_re.sub(r'\.\d{3,}$', '', rig.name)
        if name.lower().startswith('ch_'):
            return name
        # Existing local S1 projects used a Chinese rig name before storing IDs.
        if name == '南宫锦·S1 角色骨架':
            return 'ch_f_ming_fengzhao_lv_s1_billboard'
    return fallback or (rig.name if rig else '')


_GEN_EXCLUDE = _gen_re.compile(
    r'(?:^|[^a-z])(?:skin|body(?:_s\d+)?(?![_\d])|body_s\d+|facial|face|head|scalp|hair\w*|'
    r'lash|brow|eyelash|eyebrow|eye|eyes|teeth|tongue|base|fx|vfx|sim)\d*(?![a-z])'
    r'|皮肤|身体|柔肤|脸|睫毛|眉毛|头发|发际|头皮|眼睛|眼球|牙齿|舌头|素体|基体|特效', _gen_re.I)
_GEN_CLOTH = _gen_re.compile(
    r'(?:^|[^a-z])(?:body\d+|cloth(?:ing)?|outfit|sleeve|jacket|skirt|dress|pants|shirt|sock|'
    r'stocking|boot|shoe|armor|armour|ribbon|cape|jewel|gem|accessory|ornament|fabric|belt|coat)'
    r'(?:\d+)?(?![a-z])|裙|袍|衣|纱|鞋|袜|裤|袖|铠|战甲|披风|饰品|宝石|腰带|丝带|衣料|项链', _gen_re.I)


def _gen_source(mat):
    return str(mat.get('naraka_source_material') or mat.name.split(' · 还原')[0])


def _gen_clothing(mat, ob, selected=False):
    source = _gen_source(mat)
    if _GEN_EXCLUDE.search(source) or _GEN_EXCLUDE.search(ob.name):
        return False
    return bool(selected or ob.get('wardrobe_group') or mat.get('zone') or mat.get('wardrobe_zone')
                or _GEN_CLOTH.search(source) or _GEN_CLOTH.search(ob.name)
                or _gen_samplers(mat))


def _gen_samplers(mat):
    return [n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image and
            (n.name == 'NR_WardrobeMask' or any(
             _gen_re.search(r'_pm(?:\.png)?(?:\.\d{3,})?$', s, _gen_re.I)
             for s in (n.image.name, Path(n.image.filepath).name)))]


def _gen_alpha(image):
    if image.alpha_mode != 'CHANNEL_PACKED' or image.channels != 4:
        return False
    # An opaque packing channel is not a separate clothing region. Skip
    # speculative reads on oversized textures, which can cost >256 MB each.
    n = len(image.pixels)
    if not n or n > 4096*4096*4:
        return False
    import numpy as np
    pixels = np.empty(n,dtype=np.float32)
    image.pixels.foreach_get(pixels)
    return np.ptp(pixels[3::4]) > 1/255


def _gen_mask(mat, ob):
    """Find a single, unambiguous sampler and keep any existing vector mapping."""
    matches = _gen_samplers(mat)
    if not matches:
        return {}
    if len(matches) != 1:
        return {'review':'发现多张 PM 图，已保留整材质控制，请手动指定分区图。'}
    tex = matches[0]
    image = tex.image
    if image.colorspace_settings.name not in ('Non-Color','Raw') or not image.size[0]:
        return {'review':'PM 图缺失或并非非彩色数据，已保留整材质控制。'}
    vector = tex.inputs[0]
    node = vector.links[0].from_node if vector.is_linked else None
    if node and node.type == 'VECT_MATH' and node.operation == 'MULTIPLY_ADD':
        vector = node.inputs[0]
        node = vector.links[0].from_node if vector.is_linked else None
    uv = node.uv_map if node and node.type == 'UVMAP' else ''
    if not uv and (not node or node.type == 'UVMAP'):
        uv = next((layer.name for layer in ob.data.uv_layers if layer.active_render), '')
    if uv and not ob.data.uv_layers.get(uv):
        return {'review':'缺少 PM 图的坐标层 '+uv+'，请检查网格。'}
    channels = dict(R='主色', G='辅色', B='装饰')
    if _gen_alpha(image):
        channels['A'] = '描边'
    data = dict(mask=tex.name, channels=channels, source=Path(image.filepath).name or image.name,
                review='PM 图通道为候选，请检查通道含义和坐标。仅检测到变化且已打包的 Alpha 自动启用。')
    if uv:
        data['uv'] = uv
    return data


def _gen_material(mat, ob):
    kind = native_kind(mat)
    if kind or (mat.get('zone') and mat.node_tree.nodes.get('分区R')):
        data = dict(mode='native', zone=slot_label(mat,kind) if kind else mat['zone'])
        if kind in MASKS:
            suffix, uv, _ = MASKS[kind]
            data.update(source=suffix, uv=uv)
            packed = next((im for im in bpy.data.images if im.get(K+'mask') == suffix and im.packed_file), None)
            # First run on an unconverted SS1 project. The workbench already
            # handles its own directories, the panel can also use naw_root.
            if not packed and hasattr(bpy.context.window_manager,'naw_root'):
                packed = mask_image(suffix)
            if packed:
                data['packed'] = packed.name
            else:
                data['review'] = '缺少 '+suffix+'，请检查原图目录。'
        return data
    zone = mat.get('wardrobe_zone') or mat.get('zone') or mat.name
    data = dict(zone=str(zone)[:60], mode='surface', channels={'ALL':'底色'},
                properties=['metallic','roughness','opacity','emission'])
    data.update(_gen_mask(mat,ob))
    return data


def _gen_id(prefix, *names):
    # Stable when Blender changes scene iteration order or another part is added.
    return prefix + '_' + _gen_hash.sha256('\0'.join(names).encode('utf8')).hexdigest()[:16]


def _gen_presets(mat, meshes, spec):
    kind = native_kind(mat)
    styles = {'sock':SOCKS, 'arm':STYLES, 'tail':TAILS}.get(kind)
    if not styles or (kind in MASKS and not spec.get('packed')):
        return None
    options = []
    # Snapshot the legacy presets as editable values, not an instruction to
    # execute a style function when an option is clicked.
    for token, label in styles.items():
        changes = style({ID:kind, K+'mask':True}, token)
        volume = changes.pop('肩袖蓬度', None)
        values = [dict(kind='input',material=mat.name,socket=name,
                       value=list(value) if isinstance(value,tuple) else value)
                  for name,value in changes.items()]
        if volume is not None:
            for ob in meshes:
                shapes = ob.data.shape_keys
                key = shapes and shapes.key_blocks.get('肩袖蓬度 · SS1')
                if key and key.slider_min <= volume <= key.slider_max:
                    values.append(dict(kind='shape',object=ob.name,key=key.name,value=volume))
        options.append(dict(label=label,values=values))
    return dict(id=_gen_id('style',mat.name),type='buttons',label=spec['zone']+'款式',group='款式',options=options)


def _gen_controls(wear, table):
    controls = []
    masks = {}
    samples = {}
    groups = {}
    for ob,materials in wear.items():
        primary = table[materials[0].name]
        zone = primary['zone']
        group, variant = ob.get('wardrobe_group'), ob.get('wardrobe_variant')
        if isinstance(group,str) and group.strip() and isinstance(variant,str) and variant.strip():
            groups.setdefault(group.strip(),{}).setdefault(variant.strip(),[]).append(ob.name)
        mask = ob.get('SS1_mask')
        if ob.get('piece') and isinstance(mask,str) and _gen_re.fullmatch(r'[01]{18}',mask):
            masks[ob.name] = mask
        for mat in materials:
            if table[mat.name].get('mode') == 'native':
                samples.setdefault(mat,[]).append(ob)
        controls.append(dict(id=_gen_id('piece',ob.name),label=ob.name,group='分件 · '+zone,type='toggle',
                             targets=[dict(kind='visibility', object=ob.name)]))
        shapes = ob.data.shape_keys
        if shapes and shapes.use_relative:
            for key in shapes.key_blocks[1:]:
                if key.slider_min >= key.slider_max or key.name.startswith(('v01 ·','Shared_')):
                    continue
                controls.append(dict(id=_gen_id('morph',ob.name,key.name),type='slider',group='形态',
                                     label=ob.name+' · '+key.name,min=key.slider_min,max=key.slider_max,
                                     targets=[dict(kind='shape',object=ob.name,key=key.name)]))
    choices = []
    # Multiple meshes can belong to one variant, e.g. a left and right sleeve.
    # Write all branches explicitly so switching back never leaves an old part on.
    for group, variants in sorted(groups.items()):
        if len(variants)<2:
            continue
        options = []
        for variant, names in sorted(variants.items()):
            hidden = [name for key,items in variants.items() if key!=variant for name in items]
            options.append(dict(label=variant,values=[
                dict(kind='visibility',objects=names,value=True),
                dict(kind='visibility',objects=hidden,value=False)]))
        choices.append(dict(id=_gen_id('variant',group),label=group,group='款式',
                            type='select',options=options))
    if masks:
        options = []
        for i in range(18):
            values = []
            for bit in ('1','0'):
                names = [name for name,bits in masks.items() if bits[i]==bit]
                if names:
                    values.append(dict(kind='visibility',objects=names,value=bit=='1'))
            options.append(dict(label='组合 '+str(i+1).zfill(2),values=values))
        choices.append(dict(id='armor_sets',label='甲片组合',group='款式',type='select',options=options))
    for mat, meshes in samples.items():
        extra = _gen_presets(mat, meshes, table[mat.name])
        if extra:
            choices.append(extra)
    return choices + controls


def v3_generate(objects, asset, previous=None, selected=False):
    """Create a declarative profile. On extension never replace edited controls."""
    objects = list(objects)
    if not isinstance(asset,str) or not asset.strip():
        raise ValueError('缺少衣装资源编号')
    rigs = {owner(o) for o in objects} - {None}
    if len(rigs)>1 or (rigs and v3_asset(objects) != asset):
        raise ValueError('请核对当前衣装骨架与资源编号')
    if rigs:
        objects = [ob for ob in objects if owner(ob) in rigs]
    if previous is not None:
        if not isinstance(previous,dict) or previous.get('asset') != asset:
            raise ValueError('已有洗练配置的资源编号不匹配')
        if previous.get('schema') == 'Naraka.WardrobeProfile/3':
            v3_validate(previous,asset)
            if not selected:
                return previous
        elif previous.get('schema') != 'Naraka.WardrobeProfile/2' or not isinstance(previous.get('materials'),dict):
            raise ValueError('无法升级此洗练配置，请检查版本和材质表')
    previous = previous or {}
    legacy = previous.get('schema') == 'Naraka.WardrobeProfile/2'
    table = dict(previous.get('materials', {}))
    if legacy:
        for name, spec in table.items():
            if not isinstance(spec,dict) or not name:
                raise ValueError('旧版材质条目无效')
            if spec.get('mode') == 'native':
                continue
            item = dict(spec, mode='surface', zone=spec.get('zone') or name)
            item.setdefault('properties',['metallic','roughness','opacity','emission'])
            item.setdefault('channels', dict(R='主色',G='辅色',B='装饰',A='描边') if item.get('mask') else {'ALL':'底色'})
            if item.get('mask'):
                item['review']='已继承旧版 PM 图，请检查通道含义和坐标。'
            table[name] = item
    wear = {}
    for ob in sorted(objects,key=lambda o:o.name):
        if ob.type!='MESH' or ob.get('naraka_fx') or ob.get('naraka_lod') or ob.name.lower().startswith('fx_'):
            continue
        mats = []
        for slot in ob.material_slots:
            mat = slot.material and origin(slot.material)
            if not mat or mat in mats or not mat.node_tree:
                continue
            if legacy and table.get(mat.name,{}).get('mask'):
                item = table[mat.name]
                sampler = mat.node_tree.nodes.get(item['mask'])
                if sampler and sampler.type == 'TEX_IMAGE' and sampler.image and 'A' in item['channels']:
                    if not _gen_alpha(sampler.image):
                        item['channels'] = {k:v for k,v in item['channels'].items() if k!='A'}
            if mat.name not in table:
                native = native_kind(mat) or (mat.get('zone') and mat.node_tree.nodes.get('分区R'))
                if not native and (not _gen_clothing(mat,ob,selected) or not principal(mat)):
                    continue
                table[mat.name] = _gen_material(mat,ob)
            elif legacy and table[mat.name].get('mode')=='native':
                inferred = _gen_material(mat,ob)
                if inferred.get('mode')=='native':
                    table[mat.name] = {**inferred, **table[mat.name]}
            mats.append(mat)
        if mats:
            wear[ob] = mats
    controls = list(previous.get('controls', []))
    ids = {c['id'] for c in controls}
    controls.extend(c for c in _gen_controls(wear,table) if c['id'] not in ids)
    result = dict(previous,schema='Naraka.WardrobeProfile/3',asset=asset,materials=table,controls=controls)
    if s19_active(result):
        result['controls']=[r for r in controls if not (r.get('type')=='toggle' and
            any(t.get('object') in ('body03','body05_cb','body06') for t in r.get('targets',[])))]
    v3_validate(result,asset)
    return result


# Each action resolves against the active rig. Resolve and check ALL writes
# before touching the scene. Keep the original datablocks for rollback.
def _v3_expand(entries):
    for item in entries:
        if 'objects' in item and item['kind']=='visibility':
            for ob in item['objects']:
                yield dict(kind='visibility',object=ob,value=item.get('value'))
        else:yield item

def _v3_key(t):
    if t['kind']=='input':return ('input',t['material'],t['socket'])
    return (t['kind'],t['object'],t.get('key',''))

def _v3_all(doc):
    for row in doc.get('controls',[]):
        if 'targets' in row:yield from _v3_expand(row['targets'])
        for opt in row.get('options',[]):yield from _v3_expand(opt['values'])

def _v3_equal(a,b):
    if isinstance(a,(tuple,list)):
        return isinstance(b,(tuple,list)) and len(a)==len(b) and all(_v3_equal(x,y) for x,y in zip(a,b))
    if isinstance(a,(float,int)) and isinstance(b,(float,int)):return abs(a-b)<1e-5
    return a==b

class _V3Scope:
    def __init__(self,c,doc=None):
        self.c=c
        self.doc=doc if doc is not None else v3_profile(c)
        _v3_require(self.doc,'当前骨架没有匹配的 3.0 配置')
        self.obs={o.name:o for o in objects(c)}
        self.mats={}
        self.cache={}
        self._uis={}
        for o in self.obs.values():
            for slot in o.material_slots:
                m=slot.material
                if not m:continue
                name=origin(m).name
                if name in self.doc['materials']:
                    self.mats.setdefault(name,set()).add(m)
        self._foreign=None

    def ui(self,m):
        if m not in self._uis:self._uis[m]=node_ctrl(m)
        return self._uis[m]

    def shared(self,target):
        if self._foreign is None:
            self._foreign=set()
            for o in bpy.data.objects:
                if o.type=='MESH' and o.name not in self.obs:
                    self._foreign.add(o.data)
                    self._foreign.update(s.material for s in o.material_slots if s.material)
        return target in self._foreign

    def resolve(self,t):
        key=_v3_key(t)
        if key in self.cache:return self.cache[key]
        kind,name,field=key
        if kind=='input':
            found=self.mats.get(name,set())
            _v3_require(found,'未找到配置材质 · '+name)
            mats=[m for m in found if self.ui(m)]
            if not mats:mats=[m for m in found if m.node_tree and m.get('zone')]
            _v3_require(len(mats)==1,'请先识别整套衣装，或检查重名材质 · '+name)
            m=mats[0]
            _v3_require(m.is_editable and not self.shared(m),'材质只读或与其他骨架共用 · '+name)
            ui=self.ui(m)
            sock=ui.inputs.get(field) if ui else dict(wq_inputs(m)).get(field)
            if sock is None and ui and s19_active(self.doc):
                extra=m.node_tree.nodes.get(S19_NODE)
                if extra:sock=extra.inputs.get(field)
                if field.startswith('原色/'):sock=s19_base(m).get(field)
            _v3_require(sock is not None and (not sock.is_linked or sock.is_output) and
                        sock.type in ('INT','VALUE','RGBA'),'无效或已连接的输入 · '+field)
            result=(sock,'default_value',bool(m.get(LOCK) or m.get('锁定')))
        else:
            o=self.obs.get(name)
            _v3_require(o and o.is_editable,'找不到当前骨架下的可编辑部件 · '+name)
            locked=any(s.material and (s.material.get(LOCK) or s.material.get('锁定')) for s in o.material_slots)
            if kind=='visibility':result=(o,'hide_render',locked)
            elif kind=='shape':
                keys=o.data.shape_keys
                shape=keys and keys.key_blocks.get(field)
                _v3_require(shape and shape!=keys.reference_key and keys.is_editable and not self.shared(o.data),
                            '无效或跨骨架共享的形态键 · '+field)
                result=(shape,'value',locked)
            else:raise ValueError('不支持的目标类型')
        self.cache[key]=result
        return result

    def read(self,t):
        obj,field,_=self.resolve(t)
        if field=='hide_render':return not obj.hide_render
        v=getattr(obj,field)
        return list(v) if hasattr(v,'__iter__') else v

    def checked(self,t,v):
        obj,field,_=self.resolve(t)
        if field=='hide_render':
            _v3_require(type(v)==bool,'显隐需要布尔值')
        elif field=='value':
            _v3_require(_v3_number(v) and obj.slider_min<=v<=obj.slider_max,'形态值超界 · '+obj.name)
        elif obj.node.type=='GROUP':
            return valid_input(obj,v)
        elif obj.type=='RGBA':
            _v3_require(isinstance(v,list) and len(v)==4 and all(_v3_number(x) and 0<=x<=100 for x in v),'颜色值无效')
        else:
            _v3_require(_v3_number(v) and 0<=v<=100,'材质参数无效')
        return v

    def write(self,entries,skip_locked=False):
        changes={}
        for t in entries:
            obj,field,locked=self.resolve(t)
            if skip_locked and locked:continue
            _v3_require(not locked,'有目标已锁定，请先解锁 · '+_v3_key(t)[1])
            value=self.checked(t,t['value'])
            key=_v3_key(t)
            _v3_require(key not in changes,'选项内存在重复目标 · '+str(key))
            changes[key]=(obj,field,value,self.read(t))
        _v3_require(changes,'无可应用的未锁定选项')
        done=[]
        try:
            for obj,field,value,old in changes.values():
                if field=='hide_render':
                    visible=obj.name in self.c.view_layer.objects
                    done.append((obj,field,not old,(obj.hide_get() if visible else None,obj.hide_viewport)))
                    obj.hide_render=not value
                    if value and obj.hide_viewport:obj.hide_viewport=False
                    if visible:obj.hide_set(not value)
                else:
                    done.append((obj,field,old,None))
                    setattr(obj,field,value)
        except Exception:
            for obj,field,v,hidden in reversed(done):
                setattr(obj,field,v)
                if hidden is not None:
                    obj.hide_viewport=hidden[1]
                    if hidden[0] is not None:obj.hide_set(hidden[0])
            raise
        return len(done)

    def members(self):
        targets={}
        for t in _v3_all(self.doc):
            key=_v3_key(t)
            if key not in targets:
                targets[key]=dict(kind='input',material=key[1],socket=key[2]) if key[0]=='input' else (
                    dict(kind='shape',object=key[1],key=key[2]) if key[0]=='shape' else dict(kind='visibility',object=key[1]))
        for name,mats in self.mats.items():
            for m in mats:
                ui=self.ui(m)
                fields=[s.name for s in ui.inputs if not s.is_linked] if ui else (
                    [k for k,s in wq_inputs(m)] if m.node_tree and m.get('zone') else [])
                if ui and s19_active(self.doc):fields.extend(s19_base(m))
                for key in fields:
                    t=dict(kind='input',material=name,socket=key)
                    targets[_v3_key(t)]=t
        return targets

def v3_snapshot(c):
    scope=_V3Scope(c)
    state=[dict(t,value=scope.read(t)) for t in scope.members().values()]
    _v3_require(state,'请先接入洗练配置')
    look=dict(schema=V3_LOOK,asset=scope.doc['asset'],values=state)
    if s19_v2(scope.doc):look['star']=s19_codes(c)
    return look

def v3_restore(c,data):
    scope=_V3Scope(c)
    _v3_require(isinstance(data,dict) and data.get('schema')==V3_LOOK and data.get('asset')==scope.doc['asset'],
                '方案与当前衣装编号不一致')
    entries=data.get('values')
    _v3_targets(entries,True)
    allowed=scope.members()
    targets=list(_v3_expand(entries))
    _v3_require(all(_v3_key(t) in allowed for t in targets),'方案含未授权或已失效的目标')
    if s19_v2(scope.doc) and not any(t.get('socket')=='还原 · 分区基准' for t in targets):
        # Pre-3.2 full appearances contain multiplicative tint values.
        old_mats={t.get('material') for t in targets if t.get('socket','').endswith(' · 颜色')}
        for t in allowed.values():
            if t.get('material') in old_mats and (t.get('socket')=='还原 · 分区基准' or t.get('socket','').startswith('龙纹 · ')):
                ss=scope.resolve(t)[0]
                lim=next(v for v in ss.node.node_tree.interface.items_tree if v.item_type=='SOCKET' and v.identifier==ss.identifier)
                targets.append(dict(t,value=lim.default_value))
    if s19_relief(scope.doc):
        # Full, older presets must not inherit the last look's knit or film values.
        keyed={_v3_key(t) for t in targets}
        complete={t['material'] for t in targets if t.get('socket','').endswith(' · 颜色')}
        for key,t in allowed.items():
            if key in keyed or t.get('material') not in complete:continue
            socket=t.get('socket','')
            if t['material']==S19_MAT and socket in S19_RAISED:
                targets.append(dict(t,value=S19_RAISED[socket][2]))
            elif socket in ('还原 · 面料细节','龙纹 · 避让包边') or socket.endswith((' · 虹彩强度',' · 虹彩厚度',' · SSS强度')):
                ss=scope.resolve(t)[0]
                lim=next(v for v in ss.node.node_tree.interface.items_tree if v.item_type=='SOCKET' and v.identifier==ss.identifier)
                targets.append(dict(t,value=lim.default_value))
    if s19_active(scope.doc):
        flags={t['object']:t['value'] for t in targets if t['kind']=='visibility' and t['object'] in ('body03','body05_cb')}
        if len(flags)==1:
            name=next(iter(flags))
            targets.append(s19_show('body03' if name=='body05_cb' else 'body05_cb',not flags[name]))
        elif flags:_v3_require(flags['body03']!=flags['body05_cb'],'方案中的两种袖型必须二选一')
    # A locked choice cannot be restored halfway (e.g. long AND short skirts).
    blocked={_v3_key(t) for t in targets if scope.resolve(t)[2]}
    groups=[{_v3_key(t) for t in _v3_all({'controls':[row]})}
            for row in scope.doc.get('controls',[]) if row.get('type') in ('select','buttons')]
    while blocked:
        before=len(blocked)
        for group in groups:
            if group & blocked:blocked.update(group)
        if len(blocked)==before:break
    count=scope.write([t for t in targets if _v3_key(t) not in blocked])
    if s19_v2(scope.doc) and not blocked:s19_set_codes(c,data.get('star'))
    return count

def _v3_control(doc,key):
    row=next((v for v in doc.get('controls',[]) if v['id']==key),None)
    _v3_require(row is not None,'未找到对应的配置控件 · '+str(key))
    return row

def v3_apply(c,control_id,value):
    scope=_V3Scope(c)
    row=_v3_control(scope.doc,control_id)
    typ=row['type']
    if typ in ('select','buttons'):
        _v3_require(type(value)==int and 0<=value<len(row['options']),'款式索引无效')
        if s19_v2(scope.doc) and control_id=='s19_sleeve':
            return s19_refine(c,'SET',2,value)
        return scope.write(_v3_expand(row['options'][value]['values']))
    if typ=='toggle':_v3_require(type(value)==bool,'开关需要布尔值')
    if typ=='slider':
        _v3_require(_v3_number(value) and row.get('min',0)<=value<=row.get('max',1),'滑块不在配置区间内')
    changes=[]
    for t in _v3_expand(row['targets']):
        v=value
        if t['kind']=='input':
            sock=scope.resolve(t)[0]
            if typ=='toggle':v=int(value)
            if sock.type=='INT' and _v3_number(v):v=round(v)
        changes.append(dict(t,value=v))
    return scope.write(changes)



# S19 sock atlas. The game tables describe selection, not pixel shading.
S19_ASSET='ch_f_ming_mangjianke_lv_s19'
S19_MAT='06 · 烟墨 | 袜织'
S19_NODE='洗练 · S19 袜织图集'
S19_MAIN='袖型与丝袜'
S19_FINE='丝袜 · 纹理细调'
S19_FIELDS={
    '袜边':(0,7,5),'主纹':(0,7,5),'副纹':(0,7,1),'遮罩':(0,3,2),
    '袜口高度':(.2,.98,.72),'袜边宽度':(.02,.25,.10),'图案混合':(0,1,.65),
    '纵向拉伸':(.25,2,.8),'织物厚度':(0,2,1.),'纹样强度':(0,2,1.),
    '纹理缩放 X':(.25,12,3.),'纹理缩放 Y':(.25,12,3.),
    '纹理偏移 X':(0,1,0.),'纹理偏移 Y':(0,1,0.),
    '遮罩缩放 X':(.25,8,1.),'遮罩缩放 Y':(.25,8,1.),
    '遮罩偏移 X':(0,1,0.),'遮罩偏移 Y':(0,1,0.)}
S19_COLORS={'袜边色':(.105,.059,.028,1.),'主纹色':(.045,.025,.065,1.),'副纹色':(.16,.074,.024,1.)}

S19_DETAIL='丝袜 · 织物质感'
S19_FIBERS={'底纱浓度':(0,1,.47),'花纹浓度':(0,1,.94),'袜沿浓度':(0,1,1.),
    '侧缘加深':(0,1,.46),'袜口倾斜':(-.08,.08,0.),'袜口纹样':(0,1,1.)}
for _layer in ('底纱','花纹','袜沿'):
    for _name,_default,_min in [('粗糙度',.54,0),('金属度',0.,0),('各向异性',.14,-1),('绒布',.05,0),('散射',0.,0)]:
        S19_FIBERS[_layer+_name]=(_min,1,_default)
S19_DYES={'底纱色':(.009,.008,.012,1.)}
def s19_active(doc):
    return doc.get('asset')==S19_ASSET and doc.get('materials',{}).get(S19_MAT,{}).get('atlas') in ('s19.v1','s19.v2')

def s19_v2(doc):
    return s19_active(doc) and doc['materials'][S19_MAT]['atlas']=='s19.v2'

S19_RAISED={'织物立体感':(0,1,1.),'绣纹起伏':(0,1.5,.79),'包边起伏':(0,1.5,.86),
    '裙侧避让':(0,1,1.),'底纱纤维':(0,1,.46),'接触阴影':(0,1,.34),'丝线光泽':(0,1,.66)}
def s19_relief(doc):
    return s19_v2(doc) and doc['materials'][S19_MAT].get('relief')==1

def s19_shader(m,enhanced=False,relief=False):
    tree=m.node_tree
    if tree.nodes.get(S19_NODE):return
    images={}
    for name in ('BodyTexture','TopTexture','BodyMaskTexture'):
        n=tree.nodes.get(name+' · 备选图集')
        _v3_require(n and n.image and n.image.size[0], '缺少 S19 图集 · '+name)
        images[name]=n.image
    bsdf=principal(m)
    g=bpy.data.node_groups.new(S19_NODE,'ShaderNodeTree')
    def port(name,kind='Float',direction='INPUT'):
        return g.interface.new_socket(name=name,in_out=direction,socket_type='NodeSocket'+kind)
    port('原色','Color');port('原透明度')
    fields=dict({'图集模式':(0,1,0)},**S19_FIELDS)
    if enhanced:
        fields.update(S19_FIBERS)
        if relief:fields.update(S19_RAISED)
        port('底纱色','Color').default_value=S19_DYES['底纱色']
        for field in ('颜色','金属','粗糙','不透明'):port('调节'+field,'Color' if field=='颜色' else 'Float')
    for name,(lo,hi,val) in fields.items():
        sock=port(name,'Int' if type(val)==int else 'Float')
        sock.min_value=lo;sock.max_value=hi;sock.default_value=val
    for name,col in S19_COLORS.items():port(name,'Color').default_value=col
    port('织物颜色','Color','OUTPUT');port('织物透明度','Float','OUTPUT')
    positions={}
    def node(kind,depth):
        n=g.nodes.new(kind)
        n.location=(depth*215,-positions.get(depth,0))
        positions[depth]=positions.get(depth,0)+(350 if n.type=='TEX_IMAGE' else 220)
        return n
    def bind(a,b):
        if isinstance(a,(float,int)):b.default_value=a
        else:g.links.new(a,b)
    def depth(*args):
        return 1+max([round(a.node.location.x/215) for a in args if not isinstance(a,(float,int))]+[0])
    def op(code,a,b,sat=False):
        p=node('ShaderNodeMath',depth(a,b));p.operation=code;p.use_clamp=sat
        bind(a,p.inputs[0]);bind(b,p.inputs[1]);return p.outputs[0]
    def mul(a,b):return op('MULTIPLY',a,b)
    def add(a,b):return op('ADD',a,b)
    def sub(a,b):return op('SUBTRACT',a,b)
    def div(a,b):return op('DIVIDE',a,b)
    def clip(a):return op('MULTIPLY',a,1,True)
    def fract(a):return op('FRACT',a,0)
    def lerp(a,b,t):return add(a,mul(sub(b,a),t))
    def color(a,b,t):
        n=node('ShaderNodeMixRGB',depth(a,b,t))
        bind(t,n.inputs[0]);bind(a,n.inputs[1]);bind(b,n.inputs[2]);return n.outputs[0]
    inp=node('NodeGroupInput',0).outputs
    uv=node('ShaderNodeUVMap',-2);uv.uv_map='UV0'
    xy=node('ShaderNodeSeparateXYZ',-1);bind(uv.outputs[0],xy.inputs[0])
    u,v=xy.outputs[0],xy.outputs[1]
    if enhanced:
        # Normalise each original UV0 leg island independently. The pattern repeats in leg space.
        right=op('GREATER_THAN',u,.331)
        local_u=clip(div(sub(u,lerp(.0139,.34,right)),lerp(.3081,.308,right)))
    else:local_u=u
    def sample(tex,index,cols,rows,x,y):
        # Blender's UV origin is at the bottom. Half-texel inset avoids adjacent tiles.
        im=images[tex]
        i=inp[index]
        def axis(a,b,n,size):
            off=({'TopTexture':8,'BodyTexture':2,'BodyMaskTexture':4}[tex] if enhanced else .5)*n/size
            return div(add(a,add(off,mul(b,1-2*off))),n)
        x=axis(op('MODULO',i,cols),x,cols,im.size[0])
        y=axis(op('FLOOR',div(i,cols),0),y,rows,im.size[1])
        vec=node('ShaderNodeCombineXYZ',depth(x,y))
        bind(x,vec.inputs[0]);bind(y,vec.inputs[1])
        q=node('ShaderNodeTexImage',depth(vec.outputs[0]));q.image=im;q.extension='EXTEND';q.label=index
        bind(vec.outputs[0],q.inputs[0]);return q
    def coords(k,y):
        return [fract(add(mul(z,inp[k+'缩放 '+a]),inp[k+'偏移 '+a])) for z,a in ((u,'X'),(y,'Y'))]
    body=coords('纹理',div(v,inp['纵向拉伸']))
    if enhanced:
        body[0]=fract(add(mul(local_u,div(inp['纹理缩放 X'],3)),inp['纹理偏移 X']))
    main=sample('BodyTexture','主纹',4,2,*body).outputs[1]
    alt=sample('BodyTexture','副纹',4,2,*body).outputs[1]
    mask_uv=coords('遮罩',v)
    if enhanced:mask_uv[0]=fract(add(mul(local_u,inp['遮罩缩放 X']),inp['遮罩偏移 X']))
    mask=sample('BodyMaskTexture','遮罩',2,2,*mask_uv).outputs[1]
    pos=add(v,mul(inp['袜口倾斜'],mul(.5,op('COSINE',mul(local_u,6.2831853),0)))) if enhanced else v
    height=div(sub(pos,inp['袜口高度']),inp['袜边宽度'])
    cuff=clip(height)
    if enhanced:
        # The last two tiles contain a continuation above the band. Stretch only that portion.
        upper=clip(div(sub(pos,add(inp['袜口高度'],inp['袜边宽度'])),op('MAXIMUM',.045,sub(.98,add(inp['袜口高度'],inp['袜边宽度'])))))
        strap=add(mul(cuff,.675),mul(upper,.325))
        cuff=lerp(cuff,strap,op('GREATER_THAN',inp['袜边'],5.5))
    top=sample('TopTexture','袜边',2,4,local_u if enhanced else fract(mul(u,3)),cuff)
    sep=node('ShaderNodeSeparateColor',depth(top.outputs[0]));bind(top.outputs[0],sep.inputs[0])
    in_band=clip(mul(height,120))
    below=clip(mul(sub(1,height),120))
    edging=mul(mul(in_band,below),top.outputs[1])
    within=mul(below,lerp(1,sep.outputs[2],in_band))
    blend=mul(mask,inp['图案混合'])
    pattern=clip(mul(lerp(main,alt,blend),inp['纹样强度']))
    tint=color(inp['主纹色'],inp['副纹色'],blend)
    dyed=color(inp['原色'],tint,clip(mul(pattern,1.65)))
    dyed=color(dyed,inp['袜边色'],edging)
    coverage=clip(add(mul(within,add(.57,mul(pattern,2.6))),mul(edging,1.9)))
    alpha=clip(mul(mul(inp['原透明度'],coverage),inp['织物厚度']))
    extra=[]
    if enhanced:
        # Use independent thread coverage. Remove low-amplitude packing noise from the alpha motif.
        in_band=clip(mul(height,42))
        below=lerp(clip(mul(sub(1,height),42)),1.,op('GREATER_THAN',inp['袜边'],5.5))
        edging=clip(mul(mul(mul(in_band,below),top.outputs[1]),mul(inp['袜口纹样'],1.27)))
        within=lerp(1,sep.outputs[2],in_band)
        if relief:within=mul(within,lerp(1,below,op('GREATER_THAN',inp['袜边'],.5)))
        pattern=clip(mul(mul(clip(mul(sub(lerp(main,alt,blend),.108),1.26)),inp['纹样强度']),within))
        facing=node('ShaderNodeLayerWeight',1)
        facing.inputs[0].default_value=.5
        rim=mul(op('POWER',facing.outputs['Facing'],1.6),inp['侧缘加深'])
        yarn=lerp(inp['底纱浓度'],1,rim)
        base_alpha=mul(within,yarn)
        threads=mul(pattern,inp['花纹浓度'])
        hem=mul(edging,inp['袜沿浓度'])
        coverage=lerp(lerp(base_alpha,1,threads),1,hem)
        alpha=clip(mul(mul(coverage,inp['织物厚度']),inp['调节不透明']))
        dyed=color(color(inp['底纱色'],tint,threads),inp['袜边色'],hem)
        tint_node=node('ShaderNodeMixRGB',depth(dyed));tint_node.blend_type='MULTIPLY'
        bind(1,tint_node.inputs[0]);bind(dyed,tint_node.inputs[1]);bind(inp['调节颜色'],tint_node.inputs[2])
        dyed=tint_node.outputs[0]
        if relief:
            # Combine the original RG thread normals in tangent space. A/B still
            # carry opacity and fabric coverage and cannot serve as normal Z.
            def xyz(x,y,z):
                vec=node('ShaderNodeCombineXYZ',depth(x,y,z))
                for i,val in enumerate((x,y,z)):bind(val,vec.inputs[i])
                return vec.outputs[0]
            def vector(mode,a,b):
                n=node('ShaderNodeVectorMath',depth(a,b));n.operation=mode
                bind(a,n.inputs[0]);bind(b,n.inputs[1]);return n.outputs[0]
            def scale(a,t):
                n=node('ShaderNodeVectorMath',depth(a,t));n.operation='SCALE'
                bind(a,n.inputs[0]);bind(t,n.inputs['Scale']);return n.outputs[0]
            def xyzcomp(a):
                n=node('ShaderNodeSeparateXYZ',depth(a));bind(a,n.inputs[0]);return n.outputs
            def norm(a):
                n=node('ShaderNodeVectorMath',depth(a));n.operation='NORMALIZE'
                bind(a,n.inputs[0]);return n.outputs[0]
            weight=inp['织物立体感']
            pattern_rg=xyzcomp(color(main.node.outputs[0],alt.node.outputs[0],blend))
            motif=mul(op('SQRT',threads,0),inp['绣纹起伏'])
            band=mul(op('SQRT',hem,0),inp['包边起伏'])
            def delta(i):
                dx=add(mul(sub(pattern_rg[i],.5),motif),mul(sub(sep.outputs[i],.5),band))
                return mul(2.,dx)
            dx,dy=delta(0),delta(1)
            z=op('SQRT',op('MAXIMUM',.04,sub(1,add(mul(dx,dx),mul(dy,dy)))),0)
            nm=node('ShaderNodeNormalMap',depth(dx,dy,z)+3)
            nm.uv_map='UV0';nm.space='TANGENT';nm.label='绣线与花边 · UV0'
            bind(xyz(add(.5,mul(dx,.5)),add(.5,mul(dy,.5)),add(.5,mul(z,.5))),nm.inputs['Color'])
            geo=node('ShaderNodeNewGeometry',0)
            delta_n=vector('SUBTRACT',nm.outputs['Normal'],geo.outputs['Normal'])
            # Four neighboring samples of the same tile for a rolled edge and
            # a narrow contact shadow. The UV inset keeps them off adjacent tiles.
            topuv=top.inputs[0].links[0].from_socket
            taps=[]
            for ox,oy in [(4.,0.),(-4.,0.),(0.,4.),(0.,-4.)]:
                uvp=vector('ADD',topuv,xyz(ox/top.image.size[0],oy/top.image.size[1],0.))
                q=node('ShaderNodeTexImage',depth(uvp));q.image=top.image;q.extension='EXTEND'
                q.label='袜边 · 邻域'
                bind(uvp,q.inputs[0]);taps.append(q.outputs[1])
            avg=mul(.25,add(add(taps[0],taps[1]),add(taps[2],taps[3])))
            local=mul(mul(in_band,below),mul(inp['袜口纹样'],inp['袜沿浓度']))
            halo=mul(local,avg)
            border=clip(mul(4.,mul(hem,sub(1,clip(mul(avg,1.07))))))
            shadow=mul(weight,mul(inp['接触阴影'],mul(clip(mul(halo,2.4)),sub(1,clip(mul(hem,2.))))))
            alpha=clip(add(alpha,mul(mul(sub(1,alpha),shadow),mul(inp['织物厚度'],inp['调节不透明']))))
            # Projected in rest UV space to avoid whitening the opaque hip
            # ornament, even when body06 sits 1–2 mm above the garment.
            waist=bpy.data.images.get('S19 · 裙侧遮挡 UV0')
            if waist:
                hip=node('ShaderNodeTexImage',6)
                hip.image=waist;hip.extension='EXTEND';hip.label='髋侧花边 · UV0'
                bind(xyz(mul(u,1.5),sub(mul(v,3.),2.),0.),hip.inputs[0])
                covered=mul(inp['裙侧避让'],xyzcomp(hip.outputs[0])[0])
                alpha=mul(alpha,sub(1.,mul(covered,sub(1.,hem))))
            # Diagonal knit grain in continuous leg coordinates. Keep the
            # amplitude small compared with the atlas relief.
            yarn_uv=xyz(add(mul(local_u,.46),mul(v,.19)),mul(v,1.19),0.)
            noise=node('ShaderNodeTexNoise',depth(yarn_uv))
            noise.label='绣线纤维';bind(yarn_uv,noise.inputs[0]);noise.inputs['Scale'].default_value=460.
            noise.inputs['Detail'].default_value=1.
            grain=sub(noise.outputs['Fac'],.5)
            fiber=clip(add(threads,hem))
            nylon=mul(inp['底纱纤维'],mul(within,sub(1.,fiber)))
            knit=mul(weight,nylon)
            stitch=mul(inp['丝线光泽'],fiber)
            crown=add(mul(.38,mul(threads,inp['绣纹起伏'])),mul(inp['包边起伏'],add(mul(.47,hem),mul(.53,halo))))
            relief_height=add(crown,mul(add(mul(.17,fiber),mul(.14,nylon)),grain))
            port('原法线','Vector');port('法线','Vector','OUTPUT')
            blend_n=mul(weight,inp['图集模式'])
            base_n=norm(vector('ADD',inp['原法线'],scale(delta_n,blend_n)))
            bump=node('ShaderNodeBump',depth(base_n,relief_height)+2)
            bump.label='缎带滚边与刺绣';bump.inputs['Distance'].default_value=.00086
            bind(mul(.58,blend_n),bump.inputs['Strength']);bind(base_n,bump.inputs['Normal'])
            bind(relief_height,bump.inputs['Height'])
            extra.append(('Normal','法线',bump.outputs[0]))
            # Satin sheen follows the varying coverage rather than the whole leg.
            lustre=mul(weight,stitch)
            piping=mul(weight,border)
            mult=node('ShaderNodeMixRGB',depth(dyed,grain,lustre,piping)+5);mult.blend_type='MULTIPLY'
            bind(1.,mult.inputs[0]);bind(dyed,mult.inputs[1])
            bind(add(1.,add(mul(lustre,add(.66,mul(grain,.85))),mul(.76,piping))),mult.inputs[2])
            dyed=mult.outputs[0]
            if 'Specular IOR Level' in bsdf.inputs:
                port('原反光');port('反光','Float','OUTPUT')
                spec=clip(add(inp['原反光'],add(mul(.11,knit),add(mul(lustre,.36),mul(.14,piping)))))
                extra.append(('Specular IOR Level','反光',lerp(inp['原反光'],spec,inp['图集模式'])))

        for prop,field,adjust in [('Roughness','粗糙度','粗糙'),('Metallic','金属度','金属'),
                ('Anisotropic IOR Level','各向异性',None),('Sheen Weight','绒布',None),('Subsurface Weight','散射',None)]:
            if field=='各向异性' and 'Anisotropic' in bsdf.inputs:prop='Anisotropic'
            if prop not in bsdf.inputs:continue
            var=lerp(lerp(inp['底纱'+field],inp['花纹'+field],threads),inp['袜沿'+field],hem)
            if adjust:var=clip(add(var,inp['调节'+adjust]))
            if field=='各向异性':
                if 'Anisotropic Rotation' in bsdf.inputs:
                    port('原旋转');port('旋转','Float','OUTPUT')
                    rotation=mul(.25,op('LESS_THAN',var,0))
                    extra.append(('Anisotropic Rotation','旋转',lerp(inp['原旋转'],rotation,inp['图集模式'])))
                var=op('ABSOLUTE',var,0)
            if field=='散射':var=mul(.075,var)
            if relief and field=='粗糙度':
                var=lerp(var,add(.43,mul(.14,grain)),mul(.41,knit))
                target=add(.39,add(mul(.2,grain),mul(-.07,border)))
                var=lerp(var,target,clip(mul(1.14,lustre)))
            if relief and field=='各向异性':var=lerp(lerp(var,.37,mul(.45,knit)),.55,lustre)
            if field=='绒布':
                var=add(.028,mul(.3,var))
                if relief:var=add(var,add(mul(.048,knit),add(mul(.17,lustre),mul(.09,piping))))
            port('原'+field);port(field,'Float','OUTPUT')
            extra.append((prop,field,lerp(inp['原'+field],var,inp['图集模式'])))
        m.surface_render_method='BLENDED'
        m.use_transparency_overlap=False
    rgb=color(inp['原色'],dyed,inp['图集模式'])
    alpha=lerp(inp['原透明度'],alpha,inp['图集模式'])
    out=node('NodeGroupOutput',depth(rgb,alpha));bind(rgb,out.inputs[0]);bind(alpha,out.inputs[1])
    for prop,field,value in extra:bind(value,out.inputs[field])
    n=tree.nodes.new('ShaderNodeGroup');n.node_tree=g;n.name=n.label=S19_NODE
    if enhanced:
        for field in ('颜色','金属','粗糙','不透明'):
            tree.links.new(node_ctrl(m).outputs['底色 · '+field],n.inputs['调节'+field])
        for prop,field,value in extra:
            dst=bsdf.inputs[prop]
            if dst.is_linked:tree.links.new(dst.links[0].from_socket,n.inputs['原'+field])
            else:n.inputs['原'+field].default_value=dst.default_value
            tree.links.new(n.outputs[field],dst)
    n.width=245;n.location=(bsdf.location.x-380,bsdf.location.y-1100)
    for i,name in enumerate(('Base Color','Alpha')):
        dest=bsdf.inputs[name]
        if dest.is_linked:tree.links.new(dest.links[0].from_socket,n.inputs[i])
        else:n.inputs[i].default_value=dest.default_value
        tree.links.new(n.outputs[i],dest)

def s19_socket(key,value=None):
    t=dict(kind='input',material=S19_MAT,socket=key)
    if value is not None:t['value']=value
    return t

def s19_show(name,value):
    return dict(kind='visibility',object=name,value=value)

def s19_controls(enhanced=False,relief=False):
    def choice(key,label,opts,typ='buttons'):
        return dict(id='s19_'+key,label=label,group=S19_MAIN,type=typ,
                    options=[dict(label=l,values=v) for l,v in opts])
    rows=[choice('sleeve','袖型',[('泡泡袖',[s19_show('body03',True),s19_show('body05_cb',False)]),
                                ('半透袖',[s19_show('body03',False),s19_show('body05_cb',True)])]),
          choice('sock','丝袜',[('原款',[s19_show('body06',True),s19_socket('图集模式',0)]),
                              ('图集洗练',[s19_show('body06',True),s19_socket('图集模式',1)]),
                              ('隐藏',[s19_show('body06',False)])])]
    for i,(name,(lo,hi,val)) in enumerate(S19_FIELDS.items()):
        if type(val)==int:
            titles={'袜边':('连裤','宽边','窄边','弧边','波浪边','双环','宽吊带','细吊带'),'遮罩':('无拼接','中缝','双条','多条')}
            rows.append(choice(name,name,[('%02d'%(j+1)+(' · '+titles[name][j] if name in titles else ''),[s19_socket(name,j)]) for j in range(hi+1)],'select'))
        else:
            rows.append(dict(id='s19_'+name,label=name,group=S19_MAIN if i<10 else S19_FINE,
                             type='slider',min=lo,max=hi,targets=[s19_socket(name)]))
    for name in S19_COLORS:
        rows.append(dict(id='s19_'+name,label=name,group=S19_MAIN,type='color',targets=[s19_socket(name)]))
    if enhanced:
        for name,(lo,hi,_) in ({**S19_RAISED,**S19_FIBERS} if relief else S19_FIBERS).items():
            rows.append(dict(id='s19_'+name,label=name,group=S19_MAIN if name in ('底纱浓度','花纹浓度','侧缘加深') else S19_DETAIL,
                      type='slider',min=lo,max=hi,targets=[s19_socket(name)]))
        rows.append(dict(id='s19_底纱色',label='底纱色',group=S19_MAIN,type='color',targets=[s19_socket('底纱色')]))
    return rows

def s19_roll(c,number,sleeve=None,skip_locked=False):
    scope=_V3Scope(c)
    _v3_require(s19_active(scope.doc) and 0<=number<=999,'需要 S19 图集工程与 0–999 纹号')
    if s19_v2(scope.doc):
        targets=s19_sock_values(scope.doc,number)
        if sleeve is not None:
            pair=_v3_control(scope.doc,'s19_sleeve')['options'][sleeve]['values']
            if not any(scope.resolve(t)[2] for t in pair):targets.extend(pair)
        if skip_locked and all(scope.resolve(t)[2] for t in targets):return 0
        count=scope.write(targets,skip_locked=skip_locked)
        codes=s19_codes(c)
        if not scope.resolve(s19_show('body06',True))[2]:codes[1]=number
        if sleeve is not None and not any(scope.resolve(t)[2] for t in pair):codes[2]=sleeve
        s19_set_codes(c,codes)
        return count
    rules=scope.doc['s19_rules']
    values=[]
    for name,table in rules.items():
        segment=next((s for s in table if s[0]<=number<=s[1]),None)
        _v3_require(segment is not None,'缺少款式规则 · '+name)
        a,b,start,end=segment
        v=start+(end-start)*(number-a)/max(b-a,1)
        if type(S19_FIELDS[name][2])==int:v=math.floor(v+.5)
        values.append(s19_socket(name,v))
    values.extend([s19_show('body06',True),s19_socket('图集模式',1)])
    if sleeve is not None:
        pair=_v3_control(scope.doc,'s19_sleeve')['options'][sleeve]['values']
        if not any(scope.resolve(t)[2] for t in pair):values.extend(pair)
    if skip_locked:
        values=[t for t in values if not scope.resolve(t)[2]]
        if not values:return 0
    return scope.write(values)

def s19_base(m):
    result={}
    for key in ('洗练 · R','洗练 · G','洗练 · B'):
        n=m.node_tree.nodes.get(key)
        if n and n.type=='MIX_RGB':
            if not n.inputs[2].is_linked:result['原色/'+key]=n.inputs[2]
            if key=='洗练 · B' and not n.inputs[1].is_linked:result['原色/底层']=n.inputs[1]
    return result

def s19_legacy(c,data):
    scope=_V3Scope(c)
    _v3_require(s19_active(scope.doc) and data.get('asset')==S19_ASSET and isinstance(data.get('colors'),dict),
                '旧配色需要宁红夜 S19 图集洗练工程')
    changes=[]
    for name,colors in data['colors'].items():
        _v3_require(isinstance(colors,dict) and name in scope.mats,'旧配色缺少对应材质')
        for key,value in colors.items():
            _v3_require(key in ('洗练 · R','洗练 · G','洗练 · B','底层'),'未知配色分区')
            changes.append(dict(kind='input',material=name,socket='原色/'+key,value=value))
        for m in scope.mats[name]:
            if node_ctrl(m):
                for field,value in values(c,m,True).items():
                    changes.append(dict(kind='input',material=name,socket=field,value=value))
    if data.get('sleeve') in ('body03','body05_cb'):
        changes.extend([s19_show(n,n==data['sleeve']) for n in ('body03','body05_cb')])
    if type(data.get('mask'))==bool:changes.append(s19_show('mask_lm1',data['mask']))
    return v3_restore(c,dict(schema=V3_LOOK,asset=S19_ASSET,values=changes))


# Three independent S19 dimensions. The raw tables are data, never executable scripts.
S19_DIMS=('服色','袜款','袖型')
S19_PRESETS=('薄纱','黑丝','白丝','花袜','及膝','吊带','金属纱','素面')
S19_LIMITS=(9999,999,9)
S19_NUMS=('naw_s19_cloth','naw_s19_number','naw_s19_arm')
S19_LOCKS=('naw_hold_cloth','naw_hold_sock','naw_hold_arm')
S19_STATE='naw_s19_codes'
S19_LAST='naw_s19_previous'

def s19_extract(rule):
    _v3_require(rule['usedDigitCount']==8,'S19 规则位数不匹配')
    data={}
    for idx in (0,1,2,3,4):
        group={}
        for v in rule['ruleGroups'][idx]['ruleDatas']:
            name=v['ruleName']
            if not name.startswith('区域'):continue
            channel=name[2];field=name[4:-1]
            if field not in ('颜色','金属度','粗糙度','透明度','绒布','各向异性','SSS强度','虹彩强度','虹彩厚度'):continue
            def read(s,end):
                if field=='颜色':return s['color32'+end+'Value']['rgba']
                return round(s['vector'+end+'Value']['x'],6)
            series=[[s['subRuleStartNumber'],s['subRuleEndNumber'],read(s,'Start'),read(s,'End'),s['interpolation']] for s in v['subRules']]
            group[channel+field]=[v['ruleIndexRange']['x'],series]
        data[str(idx)]=group
    return data

def s19_lookup(source,cloth,sock):
    offset,series=source
    num=sock if offset==4 else cloth
    for a,b,x,y,kind in series:
        if a<=num<=b:
            t=(num-a)/max(1,b-a) if kind else 0.
            if kind==2:t=t*t*(3.-2.*t)
            return x,y,t
    raise ValueError('洗练表编号缺失 · '+str(num))

def s19_color(source,cloth,sock):
    a,b,t=s19_lookup(source,cloth,sock)
    def channel(i):
        v=(((a>>i)&255)*(1-t)+((b>>i)&255)*t)/255.
        return v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4
    return [channel(i) for i in (0,8,16)]+[1.]

def s19_factor(source,cloth,sock):
    a,b,t=s19_lookup(source,cloth,sock)
    return a+(b-a)*t

def s19_sock_values(doc,num,preset=''):
    vals={k:v[2] for k,v in {**S19_FIELDS,**S19_FIBERS}.items()}
    for k,rows in doc['s19_rules'].items():
        _v3_require(k in S19_FIELDS,'未知袜纹参数')
        for a,b,x,y in rows:
            if a<=num<=b:
                value=x+(y-x)*(num-a)/max(1,b-a)
                vals[k]=math.floor(value+.5) if type(S19_FIELDS[k][2])==int else value
                break
        else:raise ValueError('缺少袜纹区间 · '+k)
    table=doc['s19_table']['2']
    for ch,part,name in (('G','底纱','底纱色'),('R','花纹','主纹色'),('B','袜沿','袜边色')):
        vals[name]=s19_color(table[ch+'颜色'],0,num)
        for key,field in [('透明度','浓度'),('粗糙度','粗糙度'),('金属度','金属度'),('绒布','绒布'),('各向异性','各向异性'),('SSS强度','散射')]:
            vals[part+field]=s19_factor(table[ch+key],0,num)
    vals['副纹色']=vals['袜边色'][:]
    # Empty edge tile is the seamless stocking. Extend over the last mesh row.
    if vals['袜边']==0:vals['袜口高度']=.94
    variants={
        '薄纱':dict(底纱浓度=.21,纹样强度=.13,侧缘加深=.36,袜边=0,袜口高度=.94),
        '黑丝':dict(底纱浓度=.52,纹样强度=0.,侧缘加深=.51,袜边=0,袜口高度=.94,底纱粗糙度=.43),
        '白丝':dict(底纱浓度=.57,袜边=0,袜口高度=.94,纹样强度=0.,底纱粗糙度=.5),
        '花袜':dict(主纹=5,副纹=3,遮罩=3,图案混合=.68,袜边=5,袜口高度=.72,纹样强度=1.25,底纱浓度=.31),
        '及膝':dict(袜边=2,袜口高度=.425,袜边宽度=.065,纹样强度=.3,底纱浓度=.56),
        '吊带':dict(袜边=7,袜口高度=.695,袜边宽度=.105,主纹=1,底纱浓度=.39),
        '金属纱':dict(袜边=7,底纱浓度=.53,底纱粗糙度=.32,底纱金属度=.77,主纹=6),
        '素面':dict(袜边=0,袜口高度=.94,底纱浓度=.37,纹样强度=0.,侧缘加深=.29)}
    if preset:vals.update(variants[preset])
    if s19_relief(doc):
        vals.update({k:v[2] for k,v in S19_RAISED.items()})
        vals['底纱纤维']={'薄纱':.26,'黑丝':.56,'白丝':.45,'素面':.4,'金属纱':.29,'及膝':.52}.get(preset,.46)
        if preset in ('吊带','金属纱'):vals.update(包边起伏=.92,丝线光泽=.79)
        if preset=='花袜':vals.update(绣纹起伏=.89,丝线光泽=.74)
        if preset in ('白丝','薄纱'):vals.update(丝线光泽=.45,接触阴影=.18)
    vals['图集模式']=1
    vals.update({'底色 · 颜色':[1.,1.,1.,1.],'底色 · 金属':0.,'底色 · 粗糙':0.,'底色 · 不透明':1.})
    return [s19_show('body06',True)]+[s19_socket(k,v) for k,v in vals.items()]

def s19_cloth_values(scope,cloth,sock):
    entries=[]
    for name,spec in scope.doc['materials'].items():
        if name==S19_MAT or name not in scope.mats:continue
        group=str(spec.get('group',{'03':0,'04':0,'05':0,'08':3,'09':4}.get(name[:2],1)))
        tbl=scope.doc['s19_table'][group]
        def write(k,v):
            entries.append(dict(kind='input',material=name,socket=k,value=v))
        fabric=spec.get('fabric')==S19_FABRIC
        if fabric:
            write('还原 · 分区基准',1.)
            if group=='3':
                for a,b,x0,y0,x1,y1 in scope.doc['decal_offset']:
                    if a<=cloth<=b:
                        t=(cloth-a)/max(1,b-a)
                        # Adapt the game offset to the fixed, already cropped UV1 projection.
                        write('龙纹 · 横移',(x0+(x1-x0)*t-.5)*.085-.026)
                        write('龙纹 · 纵移',(y0+(y1-y0)*t-.13)*.72)
                        break
        for channel,zone in spec['channels'].items():
            if channel+'颜色' not in tbl:continue
            color=s19_color(tbl[channel+'颜色'],cloth,sock)
            if fabric:
                write(zone+' · 颜色',color)
                for field,prop in [('金属度','金属'),('粗糙度','粗糙'),('透明度','不透明'),('各向异性','各向异性'),('绒布','绒感')]:
                    if channel+field not in tbl:continue
                    ref=spec['refs'].get(channel,{}).get(field,0.)
                    target=s19_factor(tbl[channel+field],cloth,sock)
                    if field=='透明度' and spec.get('relief'):
                        value=target/max(.33,ref or 1.)
                        write(zone+' · '+prop,max(0.,min(3.,value)))
                    else:write(zone+' · '+prop,max(-1.,min(1.,target-ref)))
                for field in spec.get('features',{}).get(channel,[]):
                    write(zone+' · '+field,max(0.,min(1.,s19_factor(tbl[channel+field],cloth,sock))))
                continue
            k='原色/'+('底层' if channel=='A' else '洗练 · '+channel)
            write(k,color)
            write(zone+' · 颜色',[1.,1.,1.,1.])
            for field,prop,base in [('粗糙度','粗糙',.4),('金属度','金属',.4)]:
                if channel+field in tbl:
                    write(zone+' · '+prop,(s19_factor(tbl[channel+field],cloth,sock)-base)*.6)
    return entries

def s19_codes(c):
    rig=owner(c.active_object)
    return list(rig.get(S19_STATE,[0,0,0])) if rig else [0,0,0]

def s19_set_codes(c,codes):
    if not isinstance(codes,(list,tuple)) or len(codes)!=3 or not all(type(v)==int and 0<=v<=k for v,k in zip(codes,S19_LIMITS)):return
    rig=owner(c.active_object)
    if not rig or not rig.is_editable:return
    rig[S19_STATE]=list(codes)
    for field,v in zip(S19_NUMS,codes):setattr(c.window_manager,field,v)

def s19_refine(c,action,index=-1,number=None):
    scope=_V3Scope(c)
    _v3_require(s19_v2(scope.doc),'需要 S19 洗练 v03 工程')
    rig=owner(c.active_object);wm=c.window_manager
    _v3_require(rig and rig.is_editable,'请选择可编辑的角色骨架')
    if action=='PREVIOUS':
        last=rig.get(S19_LAST,'')
        _v3_require(isinstance(last,str) and 0<len(last)<V3_SIZE,'没有可复原的记录')
        current=v3_snapshot(c)
        count=v3_restore(c,json.loads(last))
        rig[S19_LAST]=json.dumps(current,ensure_ascii=False)
        return count
    old=s19_codes(c)
    codes=old[:];preset=''
    writes=[];changing=[]
    for i,limit in enumerate(S19_LIMITS):
        if index>=0 and i!=index:continue
        if getattr(wm,S19_LOCKS[i]):continue
        if i==2:
            pair=_v3_control(scope.doc,'s19_sleeve')['options'][0]['values']
            if any(scope.resolve(t)[2] for t in pair):continue
        if i==1 and scope.resolve(s19_show('body06',True))[2]:continue
        if i==0 and all(scope.resolve(dict(kind='input',material=k,socket='原色/洗练 · R'))[2] for k in scope.mats if k!=S19_MAT):continue
        if action=='RANDOM':
            val=random.randrange(limit+1)
            if i==2:val=random.choice([0,random.randint(1,9)])
        elif action=='PRESET':
            _v3_require(i==1 and type(number)==int and 0<=number<len(S19_PRESETS),'款式无效')
            val=[120,248,996,860,571,906,969,0][number]
            preset=S19_PRESETS[number]
        elif action=='RESET':val=0
        else:val=getattr(wm,S19_NUMS[i]) if number is None else number
        _v3_require(type(val)==int and 0<=val<=limit,'输入编号超出范围')
        codes[i]=val;changing.append(i)
    _v3_require(changing,'当前星格或关联材质已锁定')
    if 0 in changing:
        if action=='RESET':
            for mat in bindings(c):
                if origin(mat).name==S19_MAT:continue
                original=scope.doc['materials'][origin(mat).name].get('initial',{})
                for field,value in values(c,mat,True).items():
                    writes.append(dict(kind='input',material=origin(mat).name,socket=field,value=original.get(field,value)))
                for key,sock in s19_base(origin(mat)).items():
                    writes.append(dict(kind='input',material=origin(mat).name,socket=key,value=list(sock.default_value)))
        else:writes.extend(s19_cloth_values(scope,codes[0],codes[1]))
    if 1 in changing:
        writes.extend(s19_sock_values(scope.doc,codes[1],preset))
        if s19_relief(scope.doc) and 0 not in changing and wm.naw_s19_link and not wm.naw_hold_cloth:
            for t in s19_cloth_values(scope,*codes[:2]):
                spec=scope.doc['materials'][t['material']]
                if spec.get('group')!=0 or not t['socket'].startswith(spec['channels']['G']+' · '):continue
                if scope.read(dict(t,socket='还原 · 分区基准'))>.5:writes.append(t)
    if 2 in changing:writes.extend(_v3_control(scope.doc,'s19_sleeve')['options'][int(codes[2]!=0)]['values'])
    previous=v3_snapshot(c)
    count=scope.write(writes,skip_locked=True)
    rig[S19_LAST]=json.dumps(previous,ensure_ascii=False)
    s19_set_codes(c,codes)
    return count


def s19_panel(box,c,doc,groups,current):
    wm=c.window_manager
    scope=_V3Scope(c,doc)
    row=box.row(align=True)
    row.label(text='星格 · 参考号 %04d / %03d / %d'%tuple(s19_codes(c)))
    _v3_button(row,'回填','FILL_STARS',tip='把上次记录的参考号填回输入框，手动改动请用完整方案保存')
    def act(row,label,k,index=-1,icon='NONE',tip=''):
        _v3_button(row,label,'REFINE',k,index,icon=icon,tip=tip or label)
    for i,(name,prop,hold) in enumerate(zip(S19_DIMS,S19_NUMS,S19_LOCKS)):
        line=box.row(align=True);locked=getattr(wm,hold)
        line.prop(wm,hold,text='',icon='LOCKED' if locked else 'UNLOCKED',toggle=True)
        inp=line.row(align=True);inp.enabled=not locked
        inp.prop(wm,prop,text=name)
        act(inp,'套用','SET',i,tip=('按四位服色应用 S19 分区配色','按三位袜号应用形态、颜色及织物','0 为泡泡袖，1–9 为半透袖')[i])
        act(inp,'','RANDOM',i,icon='FILE_REFRESH',tip='只随机'+name)
    row=box.row(align=True);row.scale_y=1.16
    act(row,'随机洗练','RANDOM',icon='FILE_REFRESH',tip='保留锁定星格和材质，重新组合其余外观')
    act(row,'按号套用','SET',icon='CHECKMARK')
    prev=row.row(align=True);prev.enabled=bool(owner(c.active_object).get(S19_LAST))
    act(prev,'复原上次','PREVIOUS',icon='LOOP_BACK',tip='切换最近两次整套洗练快照，保留已锁材质')
    colors=box.column(align=True);colors.enabled=not wm.naw_hold_cloth
    colors.label(text='服色 · 快捷试色')
    row=colors.row(align=True)
    act(row,'原配','RESET',0,tip='恢复服装、眼纱与龙纹的原始配色，不动袜款或袖型')
    for num,label in ((3680,'靛蓝'),(5432,'湖蓝'),(8374,'月白'),(9810,'绯红')):
        act(row,label,'CLOTH',num,tip='套用服色 %04d，保留袖型与袜款'%num)
    try:
        arm=box.column(align=True);arm.enabled=not wm.naw_hold_arm
        _v3_row(arm,scope,_v3_control(doc,'s19_sleeve'))
        sock=box.column(align=True)
        sock.enabled=not (wm.naw_hold_sock or scope.resolve(s19_show('body06',True))[2])
        if s19_relief(doc):
            linked=sock.row()
            linked.enabled=not wm.naw_hold_cloth
            linked.prop(wm,'naw_s19_link')
        sock.label(text='丝袜 · 快捷款式')
        grid=sock.grid_flow(columns=4,even_columns=True,align=True,row_major=True)
        for i,label in enumerate(S19_PRESETS):act(grid,label,'PRESET',i)
        row=sock.row(align=True)
        for i,opt in enumerate(_v3_control(doc,'s19_sock')['options']):
            on=all(_v3_equal(scope.read(t),t['value']) for t in opt['values'])
            _v3_button(row,('旧版原款','图集洗练','隐藏')[i],'OPTION','s19_sock',i,on=on)
        visible=scope.read(s19_show('body06',True)) and scope.read(s19_socket('图集模式'))
        if visible:
            for k in ('底纱色','底纱浓度','花纹浓度','袜口高度')+(('织物立体感',) if s19_relief(doc) else ()):
                _v3_row(sock,scope,_v3_control(doc,'s19_'+k))
            if scope.read(s19_socket('袜边'))==0:
                sock.label(text='无边连裤款 · 选袜边 02–08 可调袜口',icon='INFO')
        if not details(box,wm,'naw_s19_more','图案、织物与分件细调'):return
        row=box.row(align=True)
        for group,short in ((S19_MAIN,'图案'),(S19_FINE,'坐标'),(S19_DETAIL,'织物')):
            if group in groups:_v3_button(row,short,'GROUP',index=groups.index(group),on=current==group)
        _v3_button(row,'分件','GROUPS',icon='DOWNARROW_HLT')
        if current not in (S19_MAIN,S19_FINE,S19_DETAIL):box.label(text=current)
        if current in (S19_MAIN,S19_FINE,S19_DETAIL) and not visible:
            box.label(text='先选择图集洗练或快捷款式',icon='INFO')
            return
        if current==S19_MAIN and (not scope.read(s19_socket('遮罩')) or not scope.read(s19_socket('图案混合'))):
            box.label(text='副纹需遮罩 02–04 且混合大于 0',icon='INFO')
        for d in doc['controls']:
            if d.get('group','款式')!=current or d['id'] in ('s19_sleeve','s19_sock','s19_底纱色','s19_底纱浓度','s19_花纹浓度','s19_袜口高度','s19_织物立体感'):continue
            col=box.column(align=True)
            if d['id'].startswith('s19_'):col.enabled=not wm.naw_hold_sock
            _v3_row(col,scope,d)
    except V3_ERRORS as exc:box.label(text=str(exc)[:48],icon='INFO')



# Calibrate S19 against the original regional controls. UV0 stays on the fabric;
# the separate decal mesh samples its own four channels in UV1.
S19_FABRIC='s19.fabric.1'
def s19_fabric_profile(doc,rule):
    sets=rule['shaderApplyGroups']
    for name,spec in doc['materials'].items():
        if name==S19_MAT:continue
        group={'03':0,'04':0,'05':0,'08':3,'09':4}.get(name[:2],1)
        refs={}
        for entry in sets[group]['propertyConfigs']:
            addr=entry['logicRuleIndex']
            if addr['x']!=group or not entry['useReference']:continue
            title=rule['ruleGroups'][group]['ruleDatas'][addr['y']]['ruleName']
            if not title.startswith('区域'):continue
            region,field=title[2],title[4:-1]
            ref=refs.setdefault(region,{})
            if field=='颜色':
                value=entry['colorRefValue']
                ref['gray']=sum(value[ch] for ch in 'rgb')/3
            elif field in ('金属度','粗糙度','透明度'):ref[field]=entry['singleRefValue']
        spec.update(fabric=S19_FABRIC,group=group,refs=refs)
        spec.pop('review',None)
    series=rule['ruleGroups'][3]['ruleDatas'][20]['subRules']
    doc['decal_offset']=[[s['subRuleStartNumber'],s['subRuleEndNumber'],*[s['vector'+p+'Value'][axis] for p in ('Start','End') for axis in ('x','y')]] for s in series]

def s19_decal(b):
    tex=b.t.nodes['NR_BaseColor']
    base=tex.inputs[0].links[0].from_node
    if base.type!='VECT_MATH' or base.operation!='MULTIPLY_ADD':
        raise ValueError('S19 龙纹 UV1 链与原工程不匹配')
    # Keep the existing art-directed camera crop at zero. Allow composition to
    # move within the source atlas, never move the garment or its base normals.
    scale=b.knob('龙纹 · 尺寸',1.,.6,1.5)
    x=b.knob('龙纹 · 横移',0.,-.62,.62)
    y=b.knob('龙纹 · 纵移',0.,-.45,.45)
    loc=b.node('VectorMath','龙纹 · 中心缩放');loc.operation='MULTIPLY_ADD'
    b.wire(base.outputs[0],loc.inputs[0]);b.wire(b.vector(scale,scale,1.),loc.inputs[1])
    d=b.math('SUBTRACT',1.,scale)
    b.wire(b.vector(b.add(b.mul(d,.28),x),b.add(b.mul(d,.49),y),0.),loc.inputs[2])
    for n in b.t.nodes:
        if n.type=='TEX_IMAGE' and n.image and n.inputs[0].is_linked:
            if n.inputs[0].links[0].from_node.label=='龙纹位置 · UV1':
                b.wire(loc.outputs[0],n.inputs[0])
        if n.type=='NORMAL_MAP':n.uv_map='UV1'
    # Keep a single UV transform across PM, d, MRAV and normal even when the
    # generic mask helper would otherwise construct a separate sampler.
    return b.t.nodes['PM · 换色分区']

def s19_weave(b,spec,channels,weights,planes,p):
    def lerp(a,x,y):return b.add(x,b.mul(a,b.math('SUBTRACT',y,x)))
    mode=b.knob('还原 · 分区基准',0.,0.,1.)
    mr=b.node('SeparateColor','原图 · 金属与粗糙')
    b.wire(b.t.nodes['MRAV'].outputs[0],mr.inputs[0])
    # Keep small signal differences around the selected surface reflectance.
    metal=lerp(mode,upstream(p['Metallic']),mr.outputs[0])
    rough=lerp(mode,upstream(p['Roughness']),mr.outputs[1])
    scale=0.;aniso=0.;sheen=0.
    for k,w in zip(channels,weights):
        ref=spec['refs'].get(k,{})
        gray=max(.25,min(1.,ref.get('gray',.63)))
        scale=b.add(scale,b.mul(w,((gray+.055)/1.055)**-2.4))
        prefix=channels[k]+' · '
        aniso=b.add(aniso,b.mul(w,b.knob(prefix+'各向异性',0.,-1.,1.)))
        sheen=b.add(sheen,b.mul(w,b.knob(prefix+'绒感',0.,0.,1.)))
    cloth=b.t.nodes['NR_BaseColor']
    tex=b.mix(1.,cloth.outputs[0],b.math('MAXIMUM',1.,scale),'MULTIPLY')
    src=b.mix(mode,upstream(p['Base Color']),tex)
    key='Anisotropic' if 'Anisotropic' in p else 'Anisotropic IOR Level'
    if key in p:
        b.wire(lerp(mode,upstream(p[key]),b.math('ABSOLUTE',aniso,0.)),p[key])
        if 'Anisotropic Rotation' in p:
            b.wire(b.mul(mode,b.mul(.25,b.math('LESS_THAN',aniso,0.))),p['Anisotropic Rotation'])
    if 'Sheen Weight' in p:
        b.wire(lerp(mode,upstream(p['Sheen Weight']),b.add(.018,b.mul(.18,sheen))),p['Sheen Weight'])
    if 'Coat Weight' in p:
        b.wire(lerp(mode,upstream(p['Coat Weight']),.025),p['Coat Weight'])
    if spec['group']==3:
        # Preserve the decalled relief on its own mesh. Backing satin is a
        # separate UV0 mesh and is intentionally visible between the stitches.
        for n in b.t.nodes:
            if n.type=='NORMAL_MAP':
                b.wire(b.knob('龙纹 · 浮雕',.72,0.,1.5),n.inputs['Strength'])
    if spec['zone'].startswith('05'):
        b.m.surface_render_method='BLENDED'
        b.m.use_transparency_overlap=False
    return mode,metal,rough,src



def s19_finish_surface(b,spec,channels,weights,planes,p,mode,metal,rough,base,opacity):
    # Resolve UV0 garment weave separately from the moving UV1 embroidery.
    zone=spec['zone'][:2]
    def lerp(t,x,y):return b.add(x,b.mul(t,b.math('SUBTRACT',y,x)))
    def invert(x):return b.math('SUBTRACT',1.,x)
    coord=b.node('UVMap','底布 · 连续坐标')
    coord.uv_map='UV0'
    uv=coord.outputs[0]
    if zone=='08':
        backing=bpy.data.materials.get('07 · 前后裙缎')
        source=backing and backing.node_tree and backing.node_tree.nodes.get('PM · 换色分区')
        if source and source.image:
            mask=b.node('TexImage','底裙 · 避开金属包边')
            mask.image=source.image
            b.wire(uv,mask.inputs[0])
            separate=b.node('SeparateColor','底布范围 R + A')
            b.wire(mask.outputs[0],separate.inputs[0])
            keep=b.add(separate.outputs[0],mask.outputs[1],True)
            opacity=b.mul(opacity,lerp(b.knob('龙纹 · 避让包边',1.),1.,keep))
    highlights={'02':'G','03':'A','04':'A','05':'A','07':'G','09':'G'}
    trim=planes[highlights[zone]] if zone in highlights else 0.
    # The shader is reversible. Thread detail remains visible on original colours.
    detail=b.knob('还原 · 面料细节',.78)
    weave=b.mul(detail,invert(trim))
    tone=b.mul(weave,mode)
    noise=b.node('TexNoise','局部纱线 · UV0')
    b.wire(uv,noise.inputs[0])
    noise.inputs['Scale'].default_value={'02':490.,'04':610.,'05':530.,'09':315.}.get(zone,455.)
    noise.inputs['Detail'].default_value=1.35
    grain=b.add(noise.outputs['Fac'],-.5)
    # Preserve the tangent normal and add only a low-amplitude textile bump.
    relief=b.node('Bump','原始法线 + 织物')
    relief.inputs['Distance'].default_value={'04':.00025,'09':.00018,'08':.00014}.get(zone,.00019)
    b.wire(b.mul(weave,.37),relief.inputs['Strength'])
    b.wire(upstream(p['Normal']),relief.inputs['Normal'])
    b.wire(b.add(grain,b.mul(.35,planes['R'])),relief.inputs['Height'])
    b.wire(relief.outputs[0],p['Normal'])
    rough_floor={'02':.36,'03':.39,'04':.42,'05':.45,'07':.385,'08':.33,'09':.445}[zone]
    rough=lerp(tone,rough,b.math('MAXIMUM',rough,rough_floor))
    rough=b.add(rough,b.mul(weave,b.mul(.13,grain)))
    # Keep the original regional metallic response on the metal trim.
    attenuation={'02':.18,'03':.24,'04':.36,'05':.36,'07':.2,'08':.11,'09':.38}[zone]
    metal=b.mul(metal,invert(b.mul(tone,attenuation)))
    sheen={'02':.028,'03':.085,'04':.07,'05':.097,'07':.071,'08':.052,'09':.058}[zone]
    if 'Sheen Weight' in p:
        b.wire(b.add(upstream(p['Sheen Weight']),b.mul(sheen,weave)),p['Sheen Weight'])
    # Guard white-on-white details against clipped colour multiplication.
    mid={'09':.76,'04':.78,'02':.90,'03':.94,'07':.92}.get(zone,.96)
    factor=b.add(mid,b.mul(.21,grain))
    if zone in ('09','04','02'):
        detailmap=b.node('RGBToBW','原图 · 亮暗纹样')
        b.wire(b.t.nodes['NR_BaseColor'].outputs[0],detailmap.inputs[0])
        contrast=b.mul(.68,b.add(detailmap.outputs[0],-.32))
        factor=b.add(factor,contrast)
    if zone in ('02','03','04','05','07','09'):
        # Darken the recessed parts of the existing brocade, including when
        # both regions are near white. Use tangent slopes, not screen space.
        bc=b.node('SeparateColor','织纹 · 切线斜率')
        b.wire(b.t.nodes['BC5'].outputs[0],bc.inputs[0])
        slopes=[b.math('ABSOLUTE',b.add(q,-.5),0.) for q in list(bc.outputs)[:2]]
        edge=b.mul(b.add(*slopes),3.5,True)
        contrast={'02':.36,'03':.40,'04':.45,'05':.17,'07':.16,'09':.34}[zone]
        factor=b.mul(factor,invert(b.mul(contrast,edge)))
        nm=b.t.nodes['切线空间']
        b.wire(lerp(weave,upstream(nm.inputs[0]),1.02 if zone!='05' else .78),nm.inputs[0])
    if zone=='04':
        # Fine bias weave on the glove. Preserve the high-frequency folds
        # already authored into the normal map and leave the piping alone.
        ribs=b.node('TexWave','手套 · 斜织')
        ribs.bands_direction='DIAGONAL'
        b.wire(uv,ribs.inputs[0])
        ribs.inputs['Scale'].default_value=158.
        ribs.inputs['Distortion'].default_value=.17
        yarn=b.add(ribs.outputs['Fac'],-.5)
        factor=b.add(factor,b.mul(.14,yarn))
        b.wire(b.add(grain,b.mul(.24,yarn)),relief.inputs['Height'])
    base=b.mix(tone,base,factor,'MULTIPLY')
    extras={}
    for k,w in zip(channels,weights):
        for field in spec.get('features',{}).get(k,[]):
            v=b.knob(channels[k]+' · '+field,0.)
            extras[field]=b.add(extras.get(field,0.),b.mul(w,v))
    if '虹彩强度' in extras and 'Thin Film Thickness' in p:
        thickness=b.add(215.,b.mul(360.,extras.get('虹彩厚度',0.)))
        b.wire(lerp(mode,upstream(p['Thin Film Thickness']),b.mul(extras['虹彩强度'],thickness)),p['Thin Film Thickness'])
    if 'SSS强度' in extras and 'Subsurface Weight' in p:
        b.wire(lerp(mode,upstream(p['Subsurface Weight']),b.mul(.042,extras['SSS强度'])),p['Subsurface Weight'])
    return metal,rough,base,opacity



# All UI definitions are fixed operator types. JSON selects data only.
def v3_props():
    return dict(naw_v3_group=StringProperty(options={'SKIP_SAVE'}),
                naw_s19_number=IntProperty(name='袜款',min=0,max=999,default=248),
                naw_s19_cloth=IntProperty(name='服色',min=0,max=9999,default=0),
                naw_s19_arm=IntProperty(name='袖型',min=0,max=9,default=0),
                naw_hold_sock=BoolProperty(name='锁住袜款',description='随机与按号时保留袜款'),
                naw_hold_arm=BoolProperty(name='锁住袖型',description='随机与按号时保留袖型'),
                naw_hold_cloth=BoolProperty(name='锁住服色',description='随机与按号时保留服色'),
                naw_s19_link=BoolProperty(name='袜号联动辅色',description='切换袜号时，按规则同步腰封、手套和袖子的辅色。仅对已按号配色且未锁定的材质生效',default=False),
                naw_s19_more=BoolProperty(name='细调参数'),
                naw_v3_legacy=BoolProperty(name='旧版参考配色'),
                naw_v3_channel=StringProperty(options={'SKIP_SAVE'}),
                naw_v3_tools=BoolProperty(),naw_v3_show=BoolProperty(default=True))

def _v3_menu(c,label,items,key,action):
    def draw(self,context):
        for i,name in enumerate(items):
            op=self.layout.operator('naw.profile',text=name)
            op.action=action
            op.key=key
            op.index=i
    c.window_manager.popup_menu(draw,title=label)

def _v3_groups(doc):
    return list(dict.fromkeys(d.get('group','款式') for d in doc.get('controls',[])))

class NAW_OT_profile(bpy.types.Operator):
    bl_idname='naw.profile'
    bl_label='洗练配置'
    bl_options={'UNDO'}
    action:StringProperty(options={'HIDDEN'})
    key:StringProperty(options={'HIDDEN'})
    index:IntProperty(options={'HIDDEN'})
    info:StringProperty(options={'HIDDEN'})
    factor:FloatProperty(name='比例',min=0,max=1,subtype='FACTOR',precision=3)

    @classmethod
    def description(cls,context,properties):
        return properties.info or '应用当前衣装配置'

    def invoke(self,c,event):
        try:
            if self.action in ('BUILD','EXTEND','EMBED'):
                msg=('将外置配置同步至当前工程，原文本保留备份。' if self.action=='EMBED' else
                     '会在当前工程目录保存 wardrobe.json 并同步内嵌文本。已有配置会先备份。')
                return c.window_manager.invoke_confirm(self,event,title='更新洗练配置',message=msg)
            if self.action=='SLIDE':
                scope=_V3Scope(c)
                d=_v3_control(scope.doc,self.key)
                low,high=d.get('min',0),d.get('max',1)
                self.factor=(scope.read(d['targets'][0])-low)/(high-low)
                return c.window_manager.invoke_props_dialog(self,width=320,title=d['label'])
            if self.action=='OPTIONS':
                row=_v3_control(v3_profile(c),self.key)
                _v3_menu(c,row['label'],[opt['label'] for opt in row['options']],self.key,'OPTION')
                return {'FINISHED'}
            if self.action=='GROUPS':
                _v3_menu(c,'控制分组',_v3_groups(v3_profile(c)),'','GROUP')
                return {'FINISHED'}
        except V3_ERRORS as e:
            self.report({'ERROR'},str(e)[:180]);return {'CANCELLED'}
        return self.execute(c)

    def draw(self,c):
        d=_v3_control(v3_profile(c),self.key)
        v=d.get('min',0)*(1-self.factor)+d.get('max',1)*self.factor
        self.layout.prop(self,'factor',slider=True,text='联动值 %.3f'%v)

    def execute(self,c):
        wm=c.window_manager
        try:
            if self.action in ('BUILD','EXTEND'):
                count,n=v3_build(c,self.action=='EXTEND')
                self.report({'INFO'},f'已生成 {count} 个材质、{n} 个控件。请保存工程以保留内嵌配置')
            elif self.action=='EMBED':
                doc,where=_v3_read(c)
                _v3_require(doc and where=='外置','未找到与当前衣装匹配的外置配置')
                _v3_embed(_v3_encode(doc))
                self.report({'INFO'},'已同步。请保存工程以保留内嵌配置')
            elif self.action=='REFRESH':
                _v3_disk.cache_clear()
                _v3_decode.cache_clear()
                doc,_=_v3_read(c)
                _v3_require(doc,'没有匹配的 3.0 配置')
                self.report({'INFO'},'已刷新。改过遮罩或分区结构时，请先保存方案再解除并重新接入')
            elif self.action=='CHECK':
                scope=_V3Scope(c)
                missing=set(scope.doc['materials'])-set(scope.mats)
                _v3_require(not missing,'未找到材质 · '+'、'.join(sorted(missing)))
                targets=list(_v3_all(scope.doc))
                for t in targets:
                    scope.resolve(t)
                    if 'value' in t:scope.checked(t,t['value'])
                self.report({'INFO'},f'检查通过 · {len(scope.mats)} 个材质，{len(scope.cache)} 个目标')
            elif self.action=='CHANNEL':wm.naw_v3_channel=self.key
            elif self.action=='GROUP':wm.naw_v3_group=_v3_groups(v3_profile(c))[self.index]
            elif self.action=='FILL_STARS':
                for key,v in zip(S19_NUMS,s19_codes(c)):setattr(wm,key,v)
            elif self.action=='REFINE':
                i={'PRESET':1,'CLOTH':0}.get(self.key,self.index)
                s19_refine(c,self.key,i,self.index if self.key in ('PRESET','CLOTH') else None)
                self.report({'INFO'},'已更新外观 · 可复原上次')
            elif self.action=='S19_ROLL':
                number=random.randrange(1000) if self.index else wm.naw_s19_number
                s19_roll(c,number)
                wm.naw_s19_number=number
            elif self.action=='OPTION':v3_apply(c,self.key,self.index)
            elif self.action=='TOGGLE':v3_apply(c,self.key,bool(self.index))
            elif self.action=='SLIDE':
                row=_v3_control(v3_profile(c),self.key)
                v=row.get('min',0)*(1-self.factor)+row.get('max',1)*self.factor
                v3_apply(c,self.key,v)
            else:raise ValueError('请从面板选择衣装操作')
            auto_redraw(c)
            return {'FINISHED'}
        except (*V3_ERRORS, IndexError) as e:
            self.report({'ERROR'},str(e)[:180])
            return {'CANCELLED'}

V3_CLASSES=(NAW_OT_profile,)

def _v3_button(layout,label,action,key='',index=0,icon='NONE',on=False,tip=''):
    cmd=layout.operator('naw.profile',text=label,icon=icon,depress=on)
    cmd.action=action;cmd.key=key;cmd.index=index;cmd.info=tip or label

def v3_surface_draw(body,c,m,node,doc):
    groups=list(dict.fromkeys(s.name.rpartition(' · ')[0] for s in node.inputs))
    if not groups:return
    key=c.window_manager.naw_v3_channel
    if key not in groups:key=groups[0]
    spec=doc.get('materials',{}).get(origin(m).name,{})
    if spec.get('relief') and spec.get('group')==4:
        hidden={spec['channels'][k] for k in ('A','B') if k in spec['channels']}
        groups=[g for g in groups if g not in hidden]
        if key not in groups:key=groups[0]
    review=spec.get('review')
    if review:
        body.label(text='候选遮罩，请核对分区与 UV',icon='INFO')
    if s19_v2(doc) and origin(m).name!=S19_MAT:
        body.label(text='原表分区调色' if node.inputs.get('还原 · 分区基准') and node.inputs['还原 · 分区基准'].default_value>.5 else '原配叠色',icon='MATERIAL')
    if len(groups)>1:
        grid=body.grid_flow(columns=2,even_columns=True,align=True,row_major=True)
        for channel in groups:_v3_button(grid,channel,'CHANNEL',channel,on=key==channel)
    names={'分区基准':'原表分区强度','金属':'金属度偏移','粗糙':'粗糙度偏移','不透明':'不透明倍率','发光':'附加发光'}
    for s in node.inputs:
        group,_,name=s.name.rpartition(' · ')
        if group!=key or s.is_linked:continue
        body.prop(s,'default_value',text=names.get(name,name),slider=s.type!='RGBA')

def _v3_row(layout,scope,d):
    typ=d['type'];key=d['id'];label=d['label']
    if typ in ('buttons','select'):
        active=[]
        disabled=[]
        for opt in d['options']:
            targets=list(_v3_expand(opt['values']))
            locked=any(scope.resolve(t)[2] for t in targets)
            disabled.append(locked)
            active.append(all(_v3_equal(scope.read(t),t['value']) for t in targets))
        if typ=='select':
            desc=d['options'][active.index(True)]['label'] if any(active) else '自定义'
            row=layout.row()
            row.enabled=not all(disabled)
            _v3_button(row,label+'  ·  '+desc,'OPTIONS',key,icon='DOWNARROW_HLT')
        else:
            layout.label(text=label)
            grid=layout.grid_flow(columns=2,even_columns=True,align=True,row_major=True)
            for i,opt in enumerate(d['options']):
                row=grid.row();row.enabled=not disabled[i]
                _v3_button(row,opt['label'],'OPTION',key,i,on=active[i])
        return
    ts=list(_v3_expand(d['targets']))
    obj,field,_=scope.resolve(ts[0])
    row=layout.row(align=True)
    row.enabled=not any(scope.resolve(t)[2] for t in ts)
    if typ=='toggle':
        on=all(bool(scope.read(t)) for t in ts)
        _v3_button(row,label,'TOGGLE',key,int(not on),'CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT',on)
    elif typ=='color':
        _v3_require(obj.type=='RGBA','需要颜色输入')
        row.prop(obj,field,text=label)
    else:
        # Direct RNA sliders for native ranges, dialog with a bounded single
        # transaction when multiple shapes move together or bounds differ.
        _v3_require(field=='value' or obj.type in ('VALUE','INT'),'滑块需要数值输入')
        lo,hi=d.get('min',0),d.get('max',1)
        direct=field=='value' and obj.slider_min==lo and obj.slider_max==hi
        if field=='default_value' and obj.node.type=='GROUP' and obj.type in ('VALUE','INT'):
            entry=next((i for i in obj.node.node_tree.interface.items_tree
                        if i.item_type=='SOCKET' and i.identifier==obj.identifier),None)
            direct=entry and _v3_equal(entry.min_value,lo) and _v3_equal(entry.max_value,hi)
        if direct and len(ts)==1:row.prop(obj,field,text=label,slider=True)
        else:_v3_button(row,label+'  %.3f'%scope.read(ts[0]),'SLIDE',key,icon='DRIVER')

def v3_draw(ui,c):
    if not owner(c.active_object):return {}
    wm=c.window_manager
    box=ui.box()
    head=box.row(align=True)
    tools=details(head,wm,'naw_v3_tools','洗练配置 3.3')
    doc,source=_v3_read(c)
    if doc:head.label(text=source+' · %d 材质'%len(doc['materials']),icon='CHECKMARK')
    elif source:box.label(text=source,icon='INFO')
    if tools:
        box.label(text=_v3_active(c),icon='ARMATURE_DATA')
        row=box.row(align=True)
        _v3_button(row,'写入配置' if doc else '生成配置','BUILD',icon='FILE_TICK',
                   tip='按当前骨架生成 wardrobe.json，保留已有 3.0 配置')
        _v3_button(row,'追加所选','EXTEND',tip='追加同一骨架下选中的衣料材质与部件，保留已有配置')
        if doc:
            row=box.row(align=True)
            _v3_button(row,'刷新','REFRESH',icon='FILE_REFRESH')
            _v3_button(row,'检查','CHECK',icon='CHECKMARK')
            if source=='外置':_v3_button(row,'同步内嵌','EMBED')
            row=box.row(align=True)
            row.operator('naw.save',text='保存完整方案')
            row.operator('naw.load',text='加载完整方案')
    if doc and doc.get('asset')==S19_ASSET and not s19_active(doc):
        box.label(text='当前为旧版 S19 分件配置',icon='INFO')
        box.label(text='新版洗练请打开 v04 工程')
    elif doc and s19_active(doc) and not s19_relief(doc):
        box.label(text='立体织纹请使用 S19 v04 工程',icon='INFO')
    if not doc:return {}
    groups=_v3_groups(doc)
    if not groups:return doc
    if not details(box,wm,'naw_v3_show','款式与部件 · %d'%len(doc.get('controls',[]))):return doc
    current=wm.naw_v3_group if wm.naw_v3_group in groups else groups[0]
    if s19_v2(doc):
        s19_panel(box,c,doc,groups,current)
        return doc
    if s19_active(doc):
        box.label(text='3.1 图集 · 新洗练请打开 v03',icon='INFO')
        row=box.row(align=True)
        for name,short in ((S19_MAIN,'袖型与丝袜'),(S19_FINE,'纹理细调')):
            if name in groups:_v3_button(row,short,'GROUP',index=groups.index(name),on=current==name)
    if len(groups)>1:_v3_button(box,current,'GROUPS',icon='DOWNARROW_HLT')
    scope=_V3Scope(c,doc)
    for d in doc['controls']:
        if d.get('group','款式')!=current:continue
        if s19_active(doc) and d['id']=='s19_袜边':
            row=box.row(align=True)
            row.prop(wm,'naw_s19_number',text='纹号')
            _v3_button(row,'按号洗练','S19_ROLL',index=0)
            _v3_button(row,'随机袜纹','S19_ROLL',index=1)
            try:
                if scope.read(s19_socket('图集模式')) and scope.read(s19_show('body06',True)):
                    if not scope.read(s19_socket('遮罩')) or not scope.read(s19_socket('图案混合')):
                        box.label(text='副纹需遮罩 02–04 且混合大于 0',icon='INFO')
            except V3_ERRORS:pass
        try:
            if s19_active(doc) and d['id'].startswith('s19_') and d['id'] not in ('s19_sock','s19_sleeve'):
                active=scope.read(s19_socket('图集模式')) and scope.read(s19_show('body06',True))
                if not active:
                    if d['id'] in ('s19_袜边','s19_纹理缩放 X'):box.label(text='选择「图集洗练」后可调袜纹',icon='INFO')
                    continue
            _v3_row(box,scope,d)
        except V3_ERRORS as e:
            msg=str(e)
            box.label(text=(d['label']+' · '+('请先识别整套衣装' if '识别整套' in msg else msg))[:48],icon='INFO')
    return doc



class NAW_PT_panel(bpy.types.Panel):
    bl_label="衣装洗练"
    bl_idname="NAW_PT_wardrobe"
    bl_category="永劫洗练"
    bl_space_type='VIEW_3D'
    bl_region_type='UI'

    def draw(self,c):
        ui=self.layout
        wm=c.window_manager
        ob=c.active_object
        if not ob or ob.type not in {'ARMATURE','MESH'}:
            ui.label(text='选中一件衣装或角色骨架',icon='INFO')
            return
        if ob.mode!='OBJECT':
            ui.label(text='请先切回物体模式',icon='INFO')
            return
        if c.space_data.shading.type not in {'MATERIAL','RENDERED'}:
            button(ui,'PREVIEW','切换到材质预览',icon='MATERIAL')
        try:doc=v3_draw(ui,c)
        except V3_ERRORS as exc:
            ui.label(text='洗练配置不可用',icon='ERROR')
            ui.label(text=str(exc)[:48])
            doc={}
        zones=wq_zones()
        if zones:
            if not bindings(c):
                zone_panel(ui,c,zones)
                return
            # Don't mix a removable generic copy with the production nodes.
            box=ui.box()
            box.label(text='魏轻 · 检测到旧通用接入',icon='INFO')
            box.label(text='可先保存旧方案，再恢复专属分区')
            button(box,'REMOVE_ALL','解除旧通用接入',tip='解除当前骨架的旧通用接入，恢复魏轻分区。请先保存旧配色')
        try:config=mapped(c)
        except V3_ERRORS:config={}
        if config and not doc:ui.label(text='已匹配 wardrobe.json · %d 个材质'%len(config),icon='PRESET')
        mats=bindings(c)
        if not mats:
            box=ui.box()
            box.label(text='配置分区 / 原始遮罩' if config else '季莹莹 / 千丝王蛛 / 魏轻')
            r=box.row();r.scale_y=1.45
            button(r,'AUTO','识别整套衣装',icon='MOD_CLOTH',tip='自动匹配同一骨架的支持材质，保留原始槽位，跳过皮肤、脸和发丝')
            if details(box,wm,'naw_more','SS1 原图位置（可选）'):
                box.prop(wm,'naw_root',text='')
                box.label(text='移动工程后可指定衣装与权重目录')
        else:
            box=ui.box()
            if not s19_v2(doc) or details(box,wm,'naw_v3_legacy','旧版参考配色'):
                row=box.row(align=True)
                row.prop(wm,'naw_palette',text='')
                button(row,'PALETTE','套用配色',icon='COLOR',tip='套用参考色系，保留花纹和款式')
                row=box.row(align=True)
                row.prop(wm,'naw_color',text='色号')
                button(row,'NUMBER','按色号染色',tip='按 0 至 999 的 SS1 颜色区间取色，仅调整配色')
                row=box.row(align=True);row.scale_y=1.18
                button(row,'RANDOM','随机洗练',icon='FILE_REFRESH',tip='随机组合色系、袖型、拖尾和袜纹。锁定部件保持不变')
                button(row,'RESET','复位材质' if doc else '恢复原款','ALL',icon='LOOP_BACK',tip='还原未锁定材质。自定义显隐和形态请加载完整方案')
            row=box.row(align=True)
            row.operator('naw.save',text='保存方案',icon='FILE_TICK')
            row.operator('naw.load',text='载入方案',icon='FILE_FOLDER')
            current=selected(c,mats)
            grid=ui.grid_flow(columns=2,even_columns=True,align=True,row_major=True)
            for m,key in recipe_keys(mats):
                suffix=key[len(part_id(m)):] if key!=part_id(m) else ''
                button(grid,'PICK',m[LABEL]+suffix,m.name,'LOCKED' if m[LOCK] else 'NONE',m.name,current==m)
            m=current;kind=part_id(m);node=node_ctrl(m)
            box=ui.box()
            head=box.row(align=True)
            head.label(text=m[LABEL])
            button(head,'LOCK','解锁' if m[LOCK] else '锁定',icon='LOCKED' if m[LOCK] else 'UNLOCKED',tip='锁定后保留此部件，换色、洗练、复位和读入方案都跳过它')
            button(head,'RESET','复位',tip='只恢复当前未锁定部件')
            body=box.column();body.enabled=not m[LOCK]
            if kind in MASKS and not m.get(K+'mask'):
                body.label(text='缺少分区图，使用整件调节',icon='INFO')
            styles=SOCKS if kind=='sock' else (STYLES if kind=='arm' else TAILS if kind=='tail' else {}) if m.get(K+'mask') else {}
            if styles:
                grid=body.grid_flow(columns=3 if len(styles)==6 else 2,even_columns=True,align=True,row_major=True)
                for token,label in styles.items():button(grid,'STYLE',label,token)
            toggles=[s for s in node.inputs if s.type=='INT' and (s.name=='单层袜沿' or kind in MASKS and s.name in MASKS[kind][2])]
            if toggles:
                grid=body.grid_flow(columns=2 if len(toggles)>1 else 1,even_columns=True,align=True,row_major=True)
                for s in toggles:
                    button(grid,'FLIP',s.name,s.name,'CHECKBOX_HLT' if s.default_value else 'CHECKBOX_DEHLT',on=bool(s.default_value))
            shape=key_for(c,m)
            if shape:body.prop(shape,'value',text='肩袖蓬度',slider=True)
            elif kind=='arm':body.label(text='此网格的蓬度已固定',icon='INFO')
            if m.get(K+'surface'):v3_surface_draw(body,c,m,node,doc)
            else:
                for s in node.inputs:
                    if not s.is_linked and s not in toggles and s.name not in EXTRA:item(body,s)
                if details(body,wm,'naw_surface','光泽与发光'):
                    for s in node.inputs:
                        if s.name in EXTRA and not s.is_linked:item(body,s)
        if not mats or details(ui,wm,'naw_tools','继续接入或解除'):
            g=ui.box()
            g.label(text='通用材质',icon='MATERIAL')
            if ob.type=='MESH' and ob.active_material and not ob.active_material.get(ID):
                g.label(text=ob.active_material.name[:33])
                g.prop(wm,'naw_image',text='遮罩')
                button(g,'ONE','接入当前材质',tip='为活动槽创建独立副本。可选材质中已有的分区图，按 RGBA 通道染色')
            button(g,'BATCH','接入所选网格的材质',tip='同一骨架内，仅处理选中网格的原理化材质，包含选中的皮肤。按材质合并，不自动分色')
            if mats:
                button(g,'CHECK','检查洗练连接和 SS1 贴图、UV',icon='CHECKMARK')
                g.prop(wm,'naw_root',text='原图目录')
                button(g,'AUTO','识别其余支持的衣装')
                row=g.row(align=True)
                button(row,'REMOVE','解除此部件')
                button(row,'REMOVE_ALL','解除整套')
        if not mats:ui.label(text='原材质保留，接入后可解除',icon='INFO')

classes=(NAW_OT_zone,NAW_OT_action,NAW_OT_save,NAW_OT_load,*V3_CLASSES,NAW_PT_panel)
def props():
    return dict(**v3_props(),naw_zone=StringProperty(options={'SKIP_SAVE'}),naw_pieces=BoolProperty(),
                naw_mask=IntProperty(min=1,max=18,default=1),naw_filename=StringProperty(default='前台近似'),
                naw_part=StringProperty(options={'SKIP_SAVE'}),
                naw_color=IntProperty(name='色号',min=0,max=999,default=0,description='衣装色板区间，不对应游戏完整洗练编号'),
                naw_palette=EnumProperty(name='参考色',items=THEMES),
                naw_image=EnumProperty(name='遮罩',items=active_sources,description='可选已有的非彩色遮罩贴图，使用它的 UV 和各颜色通道',options={'SKIP_SAVE'}),
                naw_root=StringProperty(name='衣装原始通道',subtype='DIR_PATH'),
                naw_tools=BoolProperty(),naw_more=BoolProperty(),naw_surface=BoolProperty())

def register():
    for k,v in props().items():setattr(bpy.types.WindowManager,k,v)
    for x in classes:bpy.utils.register_class(x)

def unregister():
    for x in reversed(classes):bpy.utils.unregister_class(x)
    for k in props():
        if hasattr(bpy.types.WindowManager,k):delattr(bpy.types.WindowManager,k)
    _strings.clear()
    _profile_text.cache_clear()
    _profile_file.cache_clear()
    _v3_disk.cache_clear()
    _v3_decode.cache_clear()

if __name__=='__main__':register()

