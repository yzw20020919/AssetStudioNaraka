"""Selection, UV to 3D projection and shape fitting. Coordinates in source object space."""
import math
import numpy as np
from .detect import detect

def array(seq,key,width,dtype='f'):
    a=np.empty(len(seq)*width,dtype=dtype)
    if len(a):seq.foreach_get(key,a)
    return a.reshape(-1,width)

def normalize(a):
    return a/np.maximum(1.e-16,np.linalg.norm(a,axis=-1,keepdims=True))

def resolve_image(mat,settings):
    if settings.image:return settings.image,None
    if not mat or not mat.node_tree:return None,None
    # Prefer alpha actually wired to a surface input over unrelated packed map alphas.
    stack=[(n.inputs.get('Alpha'),0) for n in mat.node_tree.nodes if n.type=='BSDF_PRINCIPLED']
    seen=set();sockets={}
    while stack:
        socket,depth=stack.pop(0)
        if not socket or socket in seen:continue
        seen.add(socket)
        for link in socket.links:
            n=link.from_node
            if n.type=='TEX_IMAGE':
                sockets[n]=(link.from_socket.name=='Alpha',depth)
            elif n.type!='GROUP':stack.extend((s,depth+1) for s in n.inputs if s.is_linked)
    def rank(n):
        alpha,steps=sockets.get(n,(False,30));s=(n.image.name+' '+n.label).lower()
        return (50 if alpha else 14 if n in sockets else 0)-steps+sum(14 for term in ('base color','basecolor','albedo','diffuse','_d.','明度','镂空') if term in s)-sum(24 for term in ('mask','normal','rough','_n.','分区','遮罩') if term in s)
    textures=[n for n in mat.node_tree.nodes if n.type=='TEX_IMAGE' and n.image and not n.image.get('pearl_mask') and 'pearlmask' not in n.image.name.lower()]
    if not textures:return None,None
    n=max(textures,key=rank)
    upstream=n.inputs.get('Vector')
    uv=upstream.links[0].from_node.uv_map if upstream and upstream.is_linked and upstream.links[0].from_node.type=='UVMAP' else None
    return n.image,uv

def field_for(img,ch):
    w,h=img.size[:]
    if not w or not h or img.source in {'TILED','MOVIE','SEQUENCE'}:raise ValueError('需要一张可读取的普通二维贴图')
    if w*h>68000000:raise ValueError('贴图过大，请指定较小的遮罩副本')
    flat=np.empty(len(img.pixels),dtype='f')
    if len(flat)!=w*h*4:raise ValueError('请提供有四个通道的图像')
    img.pixels.foreach_get(flat)
    data=flat.reshape(h,w,4)
    if ch in ('A','R','G','B'):field=data[:,:,'RGBA'.index(ch)].copy()
    else:
        field=data[:,:,0]*.2126+data[:,:,1]*.7152+data[:,:,2]*.0722
        if ch=='INV':field=1-field
    if np.ptp(field)<1.e-6:raise ValueError('当前通道为纯色。请换透明贴图、遮罩通道，或使用沿边排珠')
    return field

def components(faces,ids):
    # Components of a selected submesh, independent of object names and source formats.
    refs={};sets={}
    for fid,face in zip(ids,faces):
        tags={refs[i] for i in face if i in refs}
        if tags:
            tag=max(tags,key=lambda x:len(sets[x][0]))
            for other in tags-{tag}:
                vs,fs=sets.pop(other);sets[tag][0].update(vs);sets[tag][1].extend(fs)
                for i in vs:refs[i]=tag
        else:tag=fid;sets[tag]=(set(),[])
        for i in face:refs[i]=tag
        sets[tag][0].update(face);sets[tag][1].append(fid)
    return sets.values()

class Surface:
    def __init__(self,o,selected,slot):
        self.obj=o;self.m=m=o.data;self.slot=slot
        self.A=np.array(o.matrix_world.to_3x3(),dtype='d')
        if abs(np.linalg.det(self.A))<1.e-14:raise ValueError('物体缩放含零值')
        self.xyz=array(m.vertices,'co',3).astype('d')
        self.vid=array(m.loops,'vertex_index',1,'i').ravel()
        self.names=[l.name for l in m.uv_layers]
        self.uv=[array(l.data,'uv',2).astype('d') for l in m.uv_layers]
        self.starts=array(m.polygons,'loop_start',1,'i').ravel()
        self.sizes=array(m.polygons,'loop_total',1,'i').ravel()
        self.keep=array(m.polygons,'material_index',1,'i').ravel()==slot
        if selected is not None:self.keep&=selected
        old=m.attributes.get('pearl_patch_id')
        if old and old.domain=='FACE' and old.data_type=='INT':self.keep&=array(old.data,'value',1,'i').ravel()==0
        self.normal=array(m.vertices,'normal',3).astype('d')
        self.loop_for=np.zeros(len(m.vertices),dtype=int)
        self.loop_for[self.vid]=np.arange(len(self.vid))
    def rec(self,loops,weights,r,center=None,norm=None):
        ids=self.vid[loops]
        c=center if center is not None else weights@self.xyz[ids]
        n=normalize(norm if norm is not None else weights@self.normal[ids])
        return dict(co=c.tolist(),normal=n.tolist(),radius=float(r),vs=ids.tolist(),mix=weights.tolist(),
                    tex=[(weights@layer[loops]).tolist() for layer in self.uv],spots=[],slot=self.slot)
    def strip(self,uv_name,dots,W,H,cfg):
        faces=array(self.m.loop_triangles,'polygon_index',1,'i').ravel()
        flags=self.keep[faces]
        it=array(self.m.loop_triangles,'loops',3,'i')[flags]
        faces=faces[flags]
        if not len(it):raise ValueError('所选面不在当前活动材质槽中，请选择对应材质')
        z=self.names.index(uv_name)
        t=self.uv[z][it]*np.array([W,H])
        valid=np.isfinite(t).all((1,2))
        t=t[valid];it=it[valid];faces=faces[valid]
        # Fit each UV triangle independently, including mirrored or stacked charts.
        e=np.stack((t[:,1]-t[:,0],t[:,2]-t[:,0]),2)
        ok=np.abs(np.linalg.det(e))>1.e-8
        if not np.any(ok):raise ValueError('所选区域没有有效的 UV 面积')
        t=t[ok];it=it[ok];faces=faces[ok];inv=np.linalg.inv(e[ok])
        positions=self.xyz[self.vid[it]]
        L=np.stack((positions[:,1]-positions[:,0],positions[:,2]-positions[:,0]),2)
        tf=self.A@L@inv
        metric=np.sqrt(np.linalg.norm(np.cross(tf[:,:,0],tf[:,:,1]),axis=1))
        lower=t.min(1);upper=t.max(1)
        origin=np.floor(lower.min(0)/[W,H]).astype(int)
        end=np.ceil(upper.max(0)/[W,H]).astype(int)
        if np.prod((end-origin).astype('d'))>128:raise ValueError('UV 重复次数过多，请缩小选区或指定另一层 UV')
        face_norm=normalize(np.cross(L[:,:,0],L[:,:,1]))
        raw=[]
        # Preindex by a coarse grid. Only visit triangles within reach of one detected bead.
        size=max(12,min(128,cfg.hi*2))
        offset=origin*np.array([W,H])
        bins={};wide=[]
        lo=np.floor((lower-offset)/size).astype(int);hi=np.floor((upper-offset)/size).astype(int)
        for ii,(x,y,a,b) in enumerate(np.column_stack((lo,hi)).tolist()):
            if (a-x+1)*(b-y+1)>100:
                wide.append(ii);continue
            for u in range(x,a+1):
                for v in range(y,b+1):bins.setdefault((u,v),[]).append(ii)
        # Disjoint UV repeats are not duplicates unless the world-space locations agree.
        for tx in range(origin[0],end[0]):
            for ty in range(origin[1],end[1]):
                for d in dots:
                    x=d['x']+tx*W;y=d['y']+ty*H
                    longest=max(d['rx'],d['ry'])*max(1.25,cfg.erase*1.15)+1.
                    local=[]
                    for u in range(math.floor((x-offset[0]-longest)/size),math.floor((x-offset[0]+longest)/size)+1):
                        for v in range(math.floor((y-offset[1]-longest)/size),math.floor((y-offset[1]+longest)/size)+1):
                            local.extend(bins.get((u,v),()))
                    if not local and not wide:continue
                    candidates=np.fromiter(set(local+wide),dtype=np.int32)
                    p=np.array([x,y])
                    reach=np.max(np.maximum(lower[candidates]-p,p-upper[candidates]),axis=1)
                    near=candidates[reach<=longest]
                    exact=candidates[reach<=.02]
                    if not len(exact):continue
                    w=np.einsum('ijk,ik->ij',inv[exact],p-t[exact,0])
                    weights=np.column_stack((1-w.sum(1),w))
                    rs=[]
                    for k in np.flatnonzero(weights.min(1)>=-1.e-5):
                        j=exact[k];r=float(metric[j]*d['r'])
                        if not 1.e-10<r<1.e8:continue
                        b=weights[k].clip(0,1);b/=b.sum()
                        co=b@positions[j]
                        if any(np.linalg.norm(self.A@(co-prev))<r*.0001 for prev in rs):continue
                        rs.append(co)
                        # Match the exact sheet and its immediate back face but leave remote UV copies alone.
                        tri=positions[near]
                        delta=np.linalg.norm(((tri.mean(1)-co)@self.A.T),axis=1)
                        far=np.linalg.norm((tri-tri.mean(1)[:,None])@self.A.T,axis=2).max(1)
                        close=near[delta<=far+r*2.25]
                        item=self.rec(it[j],b,r,norm=face_norm[j])
                        # A complete projected ellipse fits within the alpha island.
                        item['tex'][z]=[float(x/W),float(y/H)]
                        item.update(score=float(d['score']),txidx=z,ratio=[d['rx']/W,d['ry']/H],angle=d['angle'])
                        item['spots']=[dict(x=x/W,y=y/H,rx=d['rx']/W,ry=d['ry']/H,angle=d['angle'],faces=np.unique(faces[close]).tolist(),width=W,height=H)]
                        raw.append(item)
                        if len(raw)>max(30000,cfg.limit*8):raise ValueError('候选太多，请缩小选区或提高最小半径')
        return raw
    def cards(self,any_patch):
        idx=np.flatnonzero(self.keep).tolist()
        loops={i:np.arange(self.starts[i],self.starts[i]+self.sizes[i]) for i in idx}
        raw=[]
        for vs,fs in components([self.vid[loops[i]] for i in idx],idx):
            if not any_patch and (len(vs)!=4 or len(fs)>2 or sum(self.sizes[j] for j in fs)!=(4 if len(fs)==1 else 6)):continue
            all_loops=np.concatenate([loops[j]for j in fs]);ref=all_loops[np.unique(self.vid[all_loops],return_index=True)[1]]
            verts=self.xyz[self.vid[ref]]@self.A.T
            if len(ref)<3:continue
            if not any_patch:
                D=np.linalg.norm(verts[:,None]-verts[None,:],axis=2)
                lengths=np.sort(D[np.triu_indices(4,1)])
                if lengths[0]<.55*lengths[3] or lengths[4]<1.05*lengths[3]:continue
                r=float(np.mean(lengths[:4]))*.5
            else:r=float(np.linalg.norm(verts-verts.mean(0),axis=1).max())*.8
            b=np.ones(len(ref))/len(ref)
            item=self.rec(ref,b,r)
            item['spots']=[dict(whole=True,faces=fs,x=0.,y=0.,rx=1.,ry=1.,angle=0.,width=1,height=1)]
            item['spans']=[(np.ptp(layer[all_loops],axis=0)*.5).tolist() for layer in self.uv]
            raw.append(item)
        return raw
    def line(self,pairs,step,r):
        adj={}
        for i,j in pairs:
            adj.setdefault(i,[]).append(j);adj.setdefault(j,[]).append(i)
        if not adj:raise ValueError('请在编辑模式选中一条边链')
        if any(len(js)>2 for js in adj.values()):raise ValueError('边链存在分叉，请只选连续边或无分叉的环')
        out=[];visited=set()
        for start in sorted(adj,key=lambda x:len(adj[x])):
            if start in visited:continue
            path=[start];visited.add(start);prev=None
            while True:
                last=path[-1]
                ends=[j for j in adj[last] if j!=prev]
                if not ends:break
                j=ends[0];path.append(j)
                if j in visited:break
                visited.add(j);prev=last
            co=self.xyz[path]@self.A.T
            dist=np.r_[0,np.cumsum(np.linalg.norm(np.diff(co,axis=0),axis=1))]
            if dist[-1]<1.e-9:continue
            closed=path[0]==path[-1]
            count=max(3 if closed else 1,int(round(dist[-1]/step)))
            if count+len(out)>20000:raise ValueError('边链过长，请增大间距')
            for d in np.linspace(0,dist[-1],count if closed else count+1,endpoint=not closed):
                i=min(len(path)-2,max(0,np.searchsorted(dist,d,side='right')-1))
                fraction=(d-dist[i])/max(1.e-14,dist[i+1]-dist[i])
                ids=path[i:i+2];b=np.array([1-fraction,fraction])
                row=dict(co=(b@self.xyz[ids]).tolist(),radius=float(r),mix=b.tolist(),spots=[],slot=self.slot,
                         vs=ids,normal=normalize(b@self.normal[ids]).tolist(),tex=[])
                for uv in self.uv:
                    ls=self.loop_for[ids]
                    anchored=bool(len(self.vid)) and np.array_equal(self.vid[ls],ids)
                    row['tex'].append((b@uv[ls]).tolist() if anchored else [.5,.5])
                out.append(row)
        return out

