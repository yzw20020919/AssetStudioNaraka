"""Fit the SS1 necklace using its original 2048 px atlas and the object's own skin weights."""
import bpy,math,json
import numpy as np
def findxy(u,pts):
 t=u.astype('d')
 A=np.stack((t[:,1]-t[:,0],t[:,2]-t[:,0]),-1);vals=[]
 for x in pts:
  w=np.einsum('ijk,ik->ij',np.linalg.pinv(A),x-t[:,0]);w=np.c_[1-w.sum(1),w]
  i=np.argmax(w.min(1));vals.append((i,np.clip(w[i],0,1)/np.clip(w[i],0,1).sum()))
 return np.array([i for i,_ in vals]),np.array([x for _,x in vals])
xx=[187.25,205,224,243,261,279,298,317,335,354,372,391,411,431,449,467,485,503,522,541,559,577,596,614,633,653,674,692,711,736,760,785.5]
yy=[407,407,407.5,407.5,408.5,409,409.5,409,408.5,408.5,408,408,408.5,408,408,408,408,408,408,408,407.5,407.5,407.5,407.5,408.5,407.5,408,407,406.5,405.5,403.5,403]
centers=np.c_[xx,yy]

def read(seq,key,n,kind='f'):
 a=np.empty(len(seq)*n,dtype=kind);seq.foreach_get(key,a);return a.reshape(-1,n)
def unit(a):return a/np.maximum(1e-14,np.linalg.norm(a,axis=-1,keepdims=True))
def mix_weight(rows,w):
 values={}
 for row,t in zip(rows,w):
  for i,x in row:values[i]=values.get(i,0.)+float(x*t)
 a=sum(v for v in values.values() if v>1.e-7)
 return [(i,x/a) for i,x in values.items() if x>1e-7]
def convert(o,segs=16,rings=10,delta=None):
 m=o.data
 if m.get('ss1_pearls') or m.attributes.get('pearl_patch_id'):raise ValueError('当前网格已有珍珠，请在转换前的副本上使用')
 if m.shape_keys or not m.uv_layers.get('UV0') or len(m.materials)!=1 or not o.vertex_groups:raise ValueError('请选取带蒙皮和原始 UV0 的季莹莹 SS1 珠链与鞋履网格 body02')
 if not any('body02_lv_ss1' in n.image.name.lower() for s in o.material_slots if s.material and s.material.node_tree for n in s.material.node_tree.nodes if n.type=='TEX_IMAGE' and n.image):raise ValueError('未识别到季莹莹 SS1 珠链贴图，已停止。')
 if not 6<=segs<=48 or not 4<=rings<=24:raise ValueError('项链建议横向 16 段、纵向 10 环，允许 6–48 段和 4–24 环。')
 old=read(m.vertices,'co',3).astype('d')
 v=old.copy() if delta is None else old+delta
 ids=read(m.loops,'vertex_index',1,'i').ravel()
 nf=read(m.polygons,'loop_total',1,'i').ravel()
 starts=read(m.polygons,'loop_start',1,'i').ravel()
 layers=[(l.name,l.active,l.active_render)for l in m.uv_layers]
 uv=np.stack([read(l.data,'uv',2) for l in m.uv_layers],1)
 u=uv[:,m.uv_layers.find('UV0')].astype('d')*2048
 normals=read(m.corner_normals,'vector',3).astype('d')
 tri=read(m.loop_triangles,'loops',3,'i')
 if delta is not None:
  # Rotate corner normals with the local surface, keeping the authored highlights.
  def per_vertex(z):
   fn=np.cross(z[ids[tri[:,1]]]-z[ids[tri[:,0]]],z[ids[tri[:,2]]]-z[ids[tri[:,0]]])
   acc=np.zeros_like(z)
   for ii in ids[tri].T:np.add.at(acc,ii,fn)
   return unit(acc)[ids]
  before,after=per_vertex(old),per_vertex(v)
  k=np.cross(before,after);cos=np.einsum('ij,ij->i',before,after)
  cp=np.cross(k,normals)
  normals=unit(normals+cp+np.cross(k,cp)/np.maximum(1.e-9,1.+cos[:,None]))
 weight=[[(g.group,g.weight)for g in x.groups]for x in m.vertices]
 groups=[(a.name,a.lock_weight)for a in o.vertex_groups]
 slots=[(s.link,s.material) for s in o.material_slots]
 tri=read(m.loop_triangles,'loops',3,'i')
 t=u[tri];C=t.mean(1);p=v[ids[tri]].mean(1)
 keep=(C[:,0]>183)&(C[:,0]<790)&(C[:,1]>313)&(C[:,1]<425)&(p[:,2]>1.36)&(abs(p[:,0])<.13)
 if keep.sum()<38 or keep.sum()>2300:raise ValueError('项链布局不匹配，请使用保留原点位和贴图的 SS1 工程。')
 subset=np.unique(tri[keep].ravel())
 if not (u[subset,1].max()<426 and u[subset,1].min()>301):raise ValueError('贴图边界异常，未改动原网格')
 # Each half uses the same UVs. The fore and aft central pearls sit at the common seams.
 locations=[];uvmeta=[];radii=[];skin=[]
 for side in [1,-1]:
  index=np.where(keep & (p[:,0]*side>=0))[0];it,w=findxy(t[index],centers)
  for j in (range(len(xx)) if side==1 else range(len(xx)-2,0,-1)):
   jj=tri[index[it[j]]];vs=ids[jj];pos=w[j]@v[vs]
   if j in [0,len(xx)-1]:pos[0]=0.
   locations.append(pos);uvmeta.append((j,np.einsum('i,inj->nj',w[j],uv[jj])))
   skin.append(mix_weight([weight[k] for k in vs],w[j]))
   radii.append((3.06 if j%2==0 else 1.77) if j<29 else [3.38,2.01,3.68][j-29])
 L=np.array(locations);S=len(L)
 # Smooth the necklace centre line without contracting the contour.
 L+=.13*(.5*(np.roll(L,1,0)+np.roll(L,-1,0))-L)
 for j,c in enumerate(L):
  direction=unit(np.array([c[0],c[1]-.04,0.]))
  index=min(j,S-j)
  lift=np.interp(index,[0,3,8,13,18,22,24,26,28,30,31],[.92,.63,.48,.29,.12,.28,.66,.96,1.16,.85,.61])
  direction[2]=np.interp(index,[0,8,17,24],[.64,.73,.35,.12])
  L[j]+=direction*.001*(.40+lift)
 ds=np.linalg.norm(L-np.roll(L,-1,0),axis=1)
 if ds.min()<.003 or ds.max()>.014 or not all(skin):raise ValueError('项链点位或骨骼不匹配，未改动网格')
 r=np.array(radii)*.001
 ratios=np.minimum(1.,(ds-.00032)/(r+np.roll(r,-1)))
 r*=np.minimum(ratios,np.roll(ratios,1))
 # Clip the top of the necklace sheet in UV space. Keep the underlying flowers and their original texture.
 signed=u[:,1]-np.interp(u[:,0],[185,530,692,710,735,761,785],[397.15,397.15,397.15,396.5,393,394,388])
 cut=np.zeros(len(u),bool);cut[subset]=signed[subset]>0
 selected=np.where(np.logical_or.reduceat(cut,starts))[0];unchanged=~np.isin(np.arange(len(starts)),selected)
 preserved=np.repeat(unchanged,nf)
 newpos=list(v);cache={};newfaces=[];newnorm=[];newuv=[];labels=[];blend={}
 def face(vs,n,tx,patch=0):
  newfaces.append(vs);newnorm.extend(n);newuv.extend(tx);labels.append(patch)
 for j in selected:
  idx=list(range(starts[j],starts[j]+nf[j]));fi=[];no=[];tx=[]
  for x,y in zip(idx,idx[1:]+idx[:1]):
   if not cut[x]:fi.append(ids[x]);no.append(normals[x]);tx.append(uv[x])
   if cut[x]==cut[y]:continue
   a,b=ids[x],ids[y];h=float(signed[x]/(signed[x]-signed[y]));edge=(min(a,b),max(a,b))
   if edge not in cache:
    cache[edge]=len(newpos);newpos.append((1-h)*v[a]+h*v[b])
    weight.append(mix_weight([weight[a],weight[b]],[1-h,h]))
   fi.append(cache[edge]);no.append(unit((1-h)*normals[x]+h*normals[y]));tx.append((1-h)*uv[x]+h*uv[y])
  if len(fi)>=3:
   if len(fi)<=4:face(fi,no,tx)
   else:
    for j0 in range(1,len(fi)-1):
     k=[0,j0,j0+1];face([fi[z]for z in k],[no[z]for z in k],[tx[z]for z in k])
 # Spherical geometry, with one skinning vector per pearl. Keep pearl material linked through the original object slot.
 def append(co,w):
  ix=len(newpos);newpos.append(co);weight.append(w);return ix
 for i,c in enumerate(L):
  j,tc=uvmeta[i]
  outer=unit(np.array([c[0],c[1]-.04,0.]))
  ex=unit(np.cross([0,0,1],outer));ey=np.array([0.,0.,1.])
  mid=np.array(tc);offset=np.array([1.35,1.35])/2048
  if j in (0,len(xx)-1):mid[0]=np.array([335.5,408.5])/2048
  ranges={name:[*(mid[z]-offset),*(mid[z]+offset)] for z,(name,_,_) in enumerate(layers)}
  blend[str(i+1)]=dict(center=c.tolist(),radius=float(r[i]),basis_x=ex.tolist(),basis_y=ey.tolist(),uv_regions=ranges)
  ring=[];N={};U={}
  for a in range(rings+1):
   row=[];theta=math.pi*a/rings
   for b in range(1 if a in (0,rings) else segs):
    angle=2*math.pi*b/segs
    normal=np.sin(theta)*np.array([np.cos(angle),np.sin(angle),0.])+np.cos(theta)*ey
    x=append(c+normal*r[i],skin[i]);N[x]=normal;U[x]=mid+offset*np.array([normal@ex,normal@ey]);row.append(x)
   ring.append(row)
  for a in range(rings):
   for b in range(segs):
    F=[]
    for ay,bx in ((a,b),(a+1,b),(a+1,b+1),(a,b+1)):
     x=ring[ay][bx%len(ring[ay])]
     if x not in F:F.append(x)
    face(F,[N[x] for x in F],[U[x] for x in F],i+1)
 # Small separate thread segments leave the actual spheres closed.
 for i,c in enumerate(L):
  j=(i+1)%S;tangent=unit(L[j]-c);x=unit(np.cross(tangent,[0.,0.,1.]));y=np.cross(tangent,x)
  ends=[c+tangent*r[i]*1.001,L[j]-tangent*r[j]*1.001];ns=8 if segs>10 else 6
  axis=[x*np.cos(a*math.tau/ns)+y*np.sin(a*math.tau/ns) for a in range(ns)]
  rr=[[append(p0+q*.000225,skin[s])for q in axis]for s,p0 in zip([i,j],ends)]
  tex=np.tile(np.array([335.5,408.5])/2048,(len(layers),1))
  for b in range(ns):
   e=(b+1)%ns
   face([rr[0][b],rr[0][e],rr[1][e],rr[1][b]],[axis[b],axis[e],axis[e],axis[b]],[tex]*4,-1)
  for b in [0,1]:face(rr[b] if b else rr[b][::-1],[tangent*(2*b-1)]*ns,[tex]*ns,-1)
 n=np.r_[nf[unchanged],np.array(list(map(len,newfaces)),dtype='i')]
 ix=np.r_[ids[preserved],np.array([x for face0 in newfaces for x in face0],dtype='i')]
 used,inv=np.unique(ix,return_inverse=True)
 outuv=np.concatenate([uv[preserved],np.array(newuv)],0)
 outn=np.concatenate([normals[preserved],np.array(newnorm)],0)
 assert len(outuv)==len(outn)==n.sum()==len(ix) and np.isfinite(outuv).all()
 targets=np.asarray(newpos)[used]
 if not all(weight[i] and abs(sum(q for _,q in weight[i])-1)<1.e-4 for i in used):raise ValueError('原网格存在缺失权重，已取消替换')
 tmp=bpy.data.meshes.new(m.name+' · 实体珍珠')
 work=o.copy();work.data=tmp
 try:
  tmp.vertices.add(len(used));tmp.vertices.foreach_set('co',targets.astype('f').ravel())
  tmp.loops.add(len(ix));tmp.loops.foreach_set('vertex_index',inv.astype('i'))
  tmp.polygons.add(len(n));tmp.polygons.foreach_set('loop_start',np.r_[0,np.cumsum(n[:-1])].astype('i'))
  tmp.update(calc_edges=True)
  tmp.materials.append(m.materials[0])
  for name,lock in groups:
   gr=work.vertex_groups.new(name=name);gr.lock_weight=lock
  for vi,original in enumerate(used):
   for k,x in weight[original]:work.vertex_groups[k].add([vi],x,'REPLACE')
  for index,(name,active,render) in enumerate(layers):
   l=tmp.uv_layers.new(name=name,do_init=False)
   l.data.foreach_set('uv',np.ascontiguousarray(outuv[:,index],dtype='f').ravel())
   if active:l.active=True
   if render:l.active_render=True
  tmp.polygons.foreach_set('use_smooth',np.ones(len(n),bool))
  attr=tmp.attributes.new('pearl_patch_id','INT','FACE');attr.data.foreach_set('value',np.r_[np.zeros(unchanged.sum(),dtype='i'),np.int32(labels)])
  tmp['pearl_uv_data']=json.dumps(blend,ensure_ascii=False,separators=(',',':'));tmp['ss1_pearls']=S
  tmp.update();tmp.normals_split_custom_set(outn.tolist());tmp.update()
  if tmp.validate(clean_customdata=False) or len(tmp.polygons)!=len(n):raise RuntimeError('面数据验证失败，未替换原网格')
  o.data=tmp
  try:
   for slot,(link,material) in zip(o.material_slots,slots):slot.link=link;slot.material=material
   assert o.active_material==slots[0][1] and len(o.vertex_groups)==len(groups)
  except Exception:
   o.data=m
   for slot,(link,material) in zip(o.material_slots,slots):slot.link=link;slot.material=material
   raise
 finally:
  bpy.data.objects.remove(work,do_unlink=True)
  if not tmp.users:bpy.data.meshes.remove(tmp)
 return dict(count=S,removed=len(selected),radii_mm=(r*1000).round(3).tolist(),map=used)

