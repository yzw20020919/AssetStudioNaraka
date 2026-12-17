"""Per-face pearl removal masks. Work only on the caller's mesh copy.

A corner vector stores texture coordinates and an explicit zero/one gate. Other
objects can share the same material safely. Nodes are identified by persistent
batch tags, including nodes copied during Naraka Wardrobe re-connection.
"""
from collections import defaultdict
import math
import uuid
import bpy
import numpy as np

_KEY = 'pg_mask_'
_BATCH = 'pg_mask_batch'
_PASS = 'pg_mask_pass'


def _spot(s):
    """Return UV centre and the inverse ellipse matrix, with rotation in pixels."""
    x,y,rx,ry,a,w,h = (float(s.get(k, default)) for k,default in
                       [('x',0),('y',0),('rx',0),('ry',0),('angle',0),('width',1),('height',1)])
    if min(w,h,rx,ry) <= 0 or not all(map(math.isfinite,(x,y,w,h,rx,ry,a))):
        raise ValueError('珠子遮罩的半轴、角度或贴图尺寸无效')
    ca,sa = math.cos(a),math.sin(a)
    inv = np.array([[ca/rx, sa*h/(w*rx)], [-sa*w/(h*ry), ca/ry]],dtype=np.float64)
    return np.array([x,y]),inv


def _loops(mesh,indices,uv_name,spots):
    selected = defaultdict(set)
    whole = set()
    ellipses = {}
    materials = set()
    for k,s in enumerate(spots):
        face_ids = s.get('faces',())
        for f in face_ids:
            f = int(f)
            if f < 0 or f >= len(mesh.polygons):
                raise ValueError('珠子遮罩面索引超出工作网格范围')
            mi = mesh.polygons[f].material_index
            if mi not in indices:
                continue
            materials.add(mi)
            if s.get('whole'):
                whole.add(f)
            else:
                selected[f].add(k)
    groups = defaultdict(list)
    for f,ids in selected.items():
        if f in whole:
            continue
        key = tuple(sorted(ids))
        groups[key].extend(mesh.polygons[f].loop_indices)
        for k in key:
            if k not in ellipses:
                ellipses[k] = _spot(spots[k])
    if whole:
        groups[()] = [i for f in whole for i in mesh.polygons[f].loop_indices]
    if not groups:
        raise ValueError('指定材质没有匹配的珠子面')
    uv = None
    if ellipses:
        layer = mesh.uv_layers.get(uv_name)
        if layer is None:
            raise ValueError('找不到珠子所用的 UV 层 '+str(uv_name))
        uv = np.empty((len(mesh.loops),2),dtype=np.float32)
        layer.data.foreach_get('uv',uv.ravel())
    return groups,ellipses,materials,uv,len(set(selected).union(whole)),len(whole)


def _circle():
    # A shared normalized stamp is exact even with rotated, non-square source maps.
    a = (np.arange(128,dtype=np.float32)+.5-64.)/60.
    return np.clip((1.-np.hypot(a[:,None],a[None,:]))*60.+.5,0.,1.)


def _row_pack(tiles):
    """Pack cropped multi-spot patches in rows, allowing 3 pixels of filter padding."""
    largest = 2048
    factor = 1.
    for _ in range(28):
        for t in tiles:
            t['size'] = np.maximum(1,np.ceil(t['wanted']*factor)).astype(np.int32)
        area = sum((int(t['size'][0])+6)*(int(t['size'][1])+6) for t in tiles)
        if area > largest**2:
            factor *= .92*largest/math.sqrt(area)
            continue
        tiles.sort(key=lambda t:int(t['size'][1]),reverse=True)
        width = min(largest,max(math.ceil(math.sqrt(area)*1.08),max(int(t['size'][0])+6 for t in tiles)))
        x=y=h=maxx=0
        for t in tiles:
            w0,h0 = int(t['size'][0])+6,int(t['size'][1])+6
            if x+w0 > width:
                y += h
                x=h=0
            t['xy'] = np.array([x+3,y+3],dtype=np.int32)
            x += w0
            maxx=max(maxx,x)
            h=max(h,h0)
        if max(maxx,y+h)<=largest:
            return maxx,y+h
        factor *= min(.91,largest/max(maxx,y+h))
    raise ValueError('同面珠子过多，建议分批处理')


def _multi(coords,groups,ellipses,uv):
    # Distinct sets of pearls get distinct atlas rectangles. This is essential
    # for mirrored islands, and when a triangle intersects several pearls.
    tiles=[]
    for key,loops in groups.items():
        if not key:
            tiles.append(dict(key=key,loops=loops,wanted=np.array([4,4])))
            continue
        points=uv[loops].astype(np.float64)
        lo,hi=points.min(axis=0),points.max(axis=0)
        if not np.isfinite(points).all():
            raise ValueError('珠子所在面的 UV 含无效坐标')
        span=np.maximum(hi-lo,1e-10)
        # Aim for 12 pixels per minor radius, independent of source image density.
        density=np.max([np.linalg.norm(ellipses[k][1],axis=0) for k in key],axis=0)
        tiles.append(dict(key=key,loops=loops,lo=lo,span=span,
                          wanted=np.clip(np.ceil(span*density*12),4,2040)))
    w,h=_row_pack(tiles)
    stamp=np.zeros((h,w),dtype=np.float32)
    for t in tiles:
        key,loops=t['key'],t['loops']
        x,y=t['xy']
        a,b=t['size']
        if not key:
            stamp[y:y+b,x:x+a]=1.
            coords[loops]=[(x+.5*a)/w,(y+.5*b)/h,1.]
            continue
        scale=t['size']/t['span']
        coords[loops,:2]=((uv[loops]-t['lo'])*scale+t['xy'])/[w,h]
        coords[loops,2]=1.
        for k in key:
            center,inv=ellipses[k]
            cx,cy=(center-t['lo'])*scale+t['xy']
            q=inv/scale
            # Rasterize the rotated ellipse in its own small AABB, padding
            # each patch on every side for bilinear filtering at a face edge.
            sx,sy=np.linalg.norm(np.linalg.inv(q),axis=1)
            x0,x1=max(x-3,math.floor(cx-sx-1)),min(x+a+3,math.ceil(cx+sx+1))
            y0,y1=max(y-3,math.floor(cy-sy-1)),min(y+b+3,math.ceil(cy+sy+1))
            if x0>=x1 or y0>=y1:
                continue
            dx=np.arange(x0,x1,dtype=np.float32)[None,:]+.5-cx
            dy=np.arange(y0,y1,dtype=np.float32)[:,None]+.5-cy
            d=np.hypot(q[0,0]*dx+q[0,1]*dy,q[1,0]*dx+q[1,1]*dy)
            patch=stamp[y0:y1,x0:x1]
            np.maximum(patch,np.clip((1.-d)*min(sx,sy)+.5,0,1),out=patch)
    return stamp


def _raster(n,groups,ellipses,uv):
    coords=np.zeros((n,3),dtype=np.float32)
    if not ellipses:
        coords[groups[()]]=[.5,.5,1.]
        return coords,None
    if any(len(key)>1 for key in groups):
        return coords,_multi(coords,groups,ellipses,uv)
    for key,loops in groups.items():
        if key:
            center,inv=ellipses[key[0]]
            coords[loops,:2]=((uv[loops]-center)@inv.T)*(60./128.)+.5
            coords[loops,2]=1.
        else:
            coords[loops]=[.5,.5,1.]
    if not np.isfinite(coords).all():
        raise ValueError('珠子所在面 UV 无效')
    return coords,_circle()


def _pack(stamp,name):
    if stamp is None:
        return None
    h,w=stamp.shape
    im=bpy.data.images.new('珍珠遮罩 · '+name,width=w,height=h,alpha=False,float_buffer=False,is_data=True)
    im[_BATCH]=name
    im['pearl_mask']=True  # Exclude generated stamps from subsequent source scans.
    im.colorspace_settings.name='Non-Color'
    rgba=np.empty((h,w,4),dtype=np.float32)
    rgba[:,:,:3]=stamp[:,:,None]
    rgba[:,:,3]=1.
    im.pixels.foreach_set(rgba.ravel())
    im.update()
    im.pack()
    if not im.packed_file:
        raise ValueError('无法打包珍珠遮罩')
    return im

def _materials(obj,slots):
    result={}
    for i in sorted(slots):
        mat=obj.material_slots[i].material
        if mat is None:raise ValueError('珠子所在材质槽为空')
        src=mat.get('naw1_source')
        if src and not isinstance(src,bpy.types.Material):
            src=None
        sock=(str(mat.get('naw1_id','')).split('#')[0]=='sock' or
              mat.get('naw1_kind')=='sock' or
              (src or mat).name.startswith('MAT_叠玉') and '长袜' in (src or mat).name)
        for m in (mat,src):
            if not m:continue
            if not m.is_editable or not m.node_tree:
                raise ValueError('材质需要可编辑的节点树 · '+m.name)
            result[m]=result.get(m,False) or sock
    return result


def _insert(m,sock,name,im):
    tree=m.node_tree
    # SS1 rebuilds the stockings alpha from scratch on every wardrobe
    # reconnection. Only this material needs a post-shader transparency pass.
    outputs=[n for n in tree.nodes if n.type=='OUTPUT_MATERIAL' and n.inputs['Surface'].is_linked]
    bsdf=[n for n in tree.nodes if n.type=='BSDF_PRINCIPLED' and n.inputs.get('Alpha')]
    if not outputs:raise ValueError('材质未连接表面输出 · '+m.name)
    use_mix=sock or not bsdf
    anchor=outputs[0] if use_mix else bsdf[0]
    x0,y0=anchor.location.x, min(n.location.y-n.height for n in tree.nodes)-280
    def new(kind,label,x,y=0):
        n=tree.nodes.new('ShaderNode'+kind)
        n[_BATCH]=name
        n.label='珍珠 · '+label
        n.location=(x0+x,y0+y)
        n.select=False
        n.hide=True
        return n
    link=tree.links.new
    attr=new('Attribute','面坐标',-950)
    attr.attribute_type='GEOMETRY'
    attr.attribute_name=name
    split=new('SeparateXYZ','选区',-745,-70)
    link(attr.outputs['Vector'],split.inputs[0])
    gate=split.outputs[2]
    if im:
        tex=new('TexImage','原珠遮罩',-745)
        tex.image=im
        tex.interpolation='Linear'
        tex.extension='CLIP'
        link(attr.outputs['Vector'],tex.inputs[0])
        mul=new('Math','仅限所选面',-525)
        mul.operation='MULTIPLY'
        mul.use_clamp=True
        link(tex.outputs[0],mul.inputs[0])
        link(gate,mul.inputs[1])
        gate=mul.outputs[0]
    if use_mix:
        trans=new('BsdfTransparent','遮去平面珠',-285,-95)
        for i,n in enumerate(outputs):
            s=n.inputs['Surface']
            mix=new('MixShader','保留原表面',-70,-65*i)
            mix[_PASS]=1
            link(gate,mix.inputs[0])
            link(s.links[0].from_socket,mix.inputs[1])
            link(trans.outputs[0],mix.inputs[2])
            link(mix.outputs[0],s)
    else:
        inv=new('Math','保留珠外细节',-285)
        inv.operation='SUBTRACT'
        inv.inputs[0].default_value=1.
        link(gate,inv.inputs[1])
        for i,n in enumerate(bsdf):
            s=n.inputs['Alpha']
            tail=new('Math','原透明度',-70,-65*i)
            tail.operation='MULTIPLY'
            tail[_PASS]=0
            if s.is_linked:link(s.links[0].from_socket,tail.inputs[0])
            else:tail.inputs[0].default_value=s.default_value
            link(inv.outputs[0],tail.inputs[1])
            link(tail.outputs[0],s)


def remove_mask(obj,tag):
    """Remove the specified batch before the caller restores obj.data."""
    tag=str(tag)
    mesh=obj.data
    prop=_KEY+tag
    name=mesh.get(prop)
    if not name:return
    # Material copies created during detach/reconnect carry these tags too.
    for m in list(bpy.data.materials):
        tree=m.node_tree
        if not tree or not m.is_editable:continue
        nodes=[n for n in tree.nodes if n.get(_BATCH)==name]
        for n in nodes:
            if _PASS not in n:continue
            inp=n.inputs[n[_PASS]]
            upstream=inp.links[0].from_socket if inp.is_linked else None
            for l in list(n.outputs[0].links):
                target=l.to_socket
                if upstream is not None:tree.links.new(upstream,target)
                elif hasattr(target,'default_value') and hasattr(inp,'default_value'):
                    target.default_value=inp.default_value
        for n in nodes:tree.nodes.remove(n)
    for im in list(bpy.data.images):
        if im.get(_BATCH)==name and im.users==0:
            bpy.data.images.remove(im)
    attr=mesh.attributes.get(name)
    if attr:mesh.attributes.remove(attr)
    del mesh[prop]
    mesh.update()


def apply_mask(obj,mat_indices,uv_name,spots,tag):
    """Mask selected UV ellipses on an existing work mesh. Returns JSON-safe metadata."""
    if not obj or obj.type!='MESH' or obj.mode!='OBJECT':
        raise ValueError('请在物体模式选择源网格')
    mesh=obj.data
    tag=str(tag)
    prop=_KEY+tag
    if prop in mesh:raise ValueError('此批次已经接入珠子遮罩')
    if not mesh.is_editable:raise ValueError('请先创建可编辑的工作网格')
    groups,ellipses,slots,uv,count,whole=_loops(mesh,set(mat_indices),uv_name,spots)
    mats=_materials(obj,slots)
    coords,stamp=_raster(len(mesh.loops),groups,ellipses,uv)
    name=prop+'_'+uuid.uuid4().hex[:8]
    mesh[prop]=name
    try:
        attr=mesh.attributes.new(name=name,type='FLOAT_VECTOR',domain='CORNER')
        attr.data.foreach_set('vector',coords.ravel())
        mesh.update()
        im=_pack(stamp,name)
        for m,sock in mats.items():_insert(m,sock,name,im)
        return {'tag':tag,'attribute':name,'image':im.name if im else '',
                'width':int(im.size[0]) if im else 0,'height':int(im.size[1]) if im else 0,
                'packed_bytes':int(im.packed_file.size) if im else 0,
                'faces':count,'materials':[m.name for m in mats],
                'ellipses':len(ellipses),'whole_faces':whole}
    except Exception:
        remove_mask(obj,tag)
        raise

