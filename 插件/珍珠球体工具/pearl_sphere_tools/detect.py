"""Alpha/single-channel pearl detection, pixel centers at (x+.5,y+.5)."""
import numpy as np

def _peaks(mask, low, high):
    # Two chamfer sweeps. The scanline prefix minimum implements all
    # left/right updates without a per-pixel Python loop.
    h,w=mask.shape
    D=np.zeros((h+2,w+2),np.int32)
    D[1:-1,1:-1]=mask
    D*=10000000
    x=np.arange(w+2,dtype=np.int32)*12
    for A in (D,D[::-1,::-1]):
        for j in range(1,h+1):
            prev=A[j-1]; curr=A[j]
            np.minimum(curr[1:-1],np.minimum(prev[:-2],prev[2:])+17,out=curr[1:-1])
            np.minimum(curr,prev+12,out=curr)
            curr[:]=np.minimum.accumulate(curr-x)+x
    d=D[1:-1,1:-1]
    good=(d>=max(16,12*low*.42)) & (d<=12*(high*1.12+1))
    for i in range(3):
        for j in range(3):
            if i!=1 or j!=1:
                good&=d>=D[i:i+h,j:j+w]
    y,x=np.nonzero(good)
    # Prefer the middle of a plateau. Subpixel seed locations are refined
    # from threshold crossings in the next stage.
    if not len(x):return np.empty((0,3))
    s=np.zeros_like(x)
    for i in range(3):
        for j in range(3):s+=D[y+i,x+j]
    order=np.argsort(-(d[y,x]*20+s),kind='stable')
    taken=np.zeros_like(mask)
    seeds=[]
    for k in order:
        xx=int(x[k]);yy=int(y[k])
        if taken[yy,xx]:continue
        r=float(d[yy,xx])/12
        z=max(2,int(r*.82))
        taken[max(0,yy-z):yy+z+1,max(0,xx-z):xx+z+1]=True
        seeds.append((xx,yy,r))
    return np.array(seeds,dtype=float).reshape(-1,3)

def _profile(A,t,p,theta):
    # Trace straight rays only until the first boundary. A narrow line
    # connecting two dots then contaminates just a few angles.
    x,y,r=p.T
    steps=np.arange(0,np.ceil(r.max()*3.4)+3,dtype=np.float32)
    h,w=A.shape
    U=np.cos(theta);V=np.sin(theta)
    X=np.floor(x.astype('f')[:,None,None]+U[None,:,None]*steps+0.5).astype('i')
    Y=np.floor(y.astype('f')[:,None,None]+V[None,:,None]*steps+0.5).astype('i')
    z=np.zeros(X.shape,dtype='f')
    ok=(X>=0)&(X<w)&(Y>=0)&(Y<h)
    z[ok]=A[Y[ok],X[ok]]
    end=z<t;end[:,:,-1]=True
    ix=np.argmax(end,axis=2)
    # Refine only the small interval containing the first crossing.
    # Subpixel samples retain the corners of tiny diamonds.
    rad=np.maximum(0,ix[:,:,None].astype('f')+np.linspace(-1.5,.5,5,dtype='f'))
    xx=x.astype('f')[:,None,None]+U[None,:,None]*rad
    yy=y.astype('f')[:,None,None]+V[None,:,None]*rad
    ix0=np.floor(xx).astype('i')
    iy0=np.floor(yy).astype('i')
    fx=xx-ix0;fy=yy-iy0
    vals=np.zeros_like(rad)
    for m,gx in ((0,1-fx),(1,fx)):
        for n,gy in ((0,1-fy),(1,fy)):
            tx=ix0+m;ty=iy0+n
            good=(tx>=0)&(tx<w)&(ty>=0)&(ty<h)
            vals[good]+=A[ty[good],tx[good]]*(gx*gy)[good]
    end=vals<t
    end[:,:,-1]=True
    j=np.maximum(1,end.argmax(2))[:,:,None]
    a=np.take_along_axis(vals,j-1,axis=2)[:,:,0]
    b=np.take_along_axis(vals,j,axis=2)[:,:,0]
    base=np.take_along_axis(rad,j-1,axis=2)[:,:,0]
    return np.maximum(.25,base+.5*np.clip((a-t)/np.maximum(a-b,1e-8),0,1))

def _fit(p,dist,theta,lo,hi,cut):
    # Robust conic fit in a local frame. Downweight narrow spikes caused
    # by the connecting thread or a neighbouring touching bead.
    x,y,r=p.T
    scale=np.median(dist,axis=1)
    R=dist/scale[:,None]
    X=R*np.cos(theta); Y=R*np.sin(theta)
    B=np.stack((X*X,2*X*Y,Y*Y,X,Y),axis=2)
    # When a ray enters the next bead its first background sample
    # jumps to a distant radius. Separate this case from true elongation.
    ordered=np.sort(R,axis=1)
    jumps=ordered[:,1:]/ordered[:,:-1]
    jumps[:,:int(.44*R.shape[1])]=0
    j=jumps.argmax(1)
    lim=ordered[np.arange(len(x)),j]*1.01
    clipped=(jumps.max(1)>1.46)&(lim<1.68)
    W=np.where(clipped[:,None]&(R>lim[:,None]),0.,1/(1+(R/1.7)**8))
    for it in range(3):
        M=B.transpose(0,2,1)*W[:,None,:]
        lhs=M@B+np.eye(5)*.0001
        c=np.linalg.solve(lhs,M.sum(2)[:,:,None])[:,:,0]
        a,b,d,e,f=c.T
        det=np.maximum(a*d-b*b,1.e-8)
        ox=(b*f-d*e)/det*.5;oy=(b*e-a*f)/det*.5
        z=np.maximum(1-.5*(e*ox+f*oy),1.e-6)
        D=np.sqrt(np.maximum(.0001,(a[:,None]*(X-ox[:,None])**2+2*b[:,None]*(X-ox[:,None])*(Y-oy[:,None])+d[:,None]*(Y-oy[:,None])**2)/z[:,None]))
        E=np.abs(D-1)
        W=1/(1+(E/(.09+.27/scale[:,None]))**4)/(1+(R/2.1)**6)
    eig=np.hypot(a-d,2*b)
    L=(a+d-eig)*.5;H=(a+d+eig)*.5
    rx=scale*np.sqrt(z/np.maximum(L,1e-8))
    ry=scale*np.sqrt(z/np.maximum(H,1e-8))
    ang=.5*np.arctan2(-2*b,d-a)
    radius=np.sqrt(rx*ry)
    tol=.075+.42/scale
    mean=np.mean(np.minimum(E,.3),axis=1)
    support=(E<tol[:,None]*1.65).mean(1)
    score=np.clip(1-3*np.maximum(0,mean-.18/scale)-.74*(1-support),0,1)
    # Distinguish straight bevels / points and multilobed flowers from
    # an ellipse via the residual contour spectrum in the ellipse frame.
    rxcoord=((X-ox[:,None])*np.cos(ang[:,None])+(Y-oy[:,None])*np.sin(ang[:,None]))/rx[:,None]
    rycoord=((Y-oy[:,None])*np.cos(ang[:,None])-(X-ox[:,None])*np.sin(ang[:,None]))/ry[:,None]
    phi=np.arctan2(rycoord,rxcoord)
    residual=D-1.
    weighted=np.where(residual>.36,0,np.clip(residual,-.3,.30))
    harmonics=np.maximum.reduce([2*np.abs(np.mean(np.exp(1j*m*phi)*weighted,axis=1)) for m in (3,4,5,6)])
    # A true thread or another bead obscures one or two angular sectors.
    # A pointed star has several. Discount only the first two sectors.
    spikes=residual>.37
    sectors=np.sum(spikes&(~np.roll(spikes,1,axis=1)),axis=1)
    fit=np.where(spikes,0,E).sum(1)/np.maximum(1,(~spikes).sum(1))
    opposite=np.abs(np.mean(spikes*np.exp(1j*theta)[None,:],axis=1))
    chained=(sectors==2)&(opposite<.107)&(fit<.033+.20/scale)&(support>.46)
    score=np.where(chained,np.maximum(score,1.-3*fit-.48*(1-support)),score)
    score-=7.8*np.maximum(0,harmonics-.046-.085/scale)
    score-=.18*np.maximum(0,sectors-2)
    score-=2.9*np.maximum(0,opposite-.128)
    # Broad one-sided attachments are usually petals or leaves.
    score-=.09*((sectors==1)&(rx>1.64*ry)&(opposite>.10))
    score=np.clip(score,0.,1.)
    ok=(L>0)&(rx<2.9*ry)&(ry>1.25)&(radius>=lo)&(radius<=hi)&(np.hypot(ox,oy)<.53)&((support>=.72)|chained)&(score>=cut)
    result=[]
    for i in np.flatnonzero(ok):
        result.append(dict(x=float(x[i]+.5+ox[i]*scale[i]),y=float(y[i]+.5+oy[i]*scale[i]),
            r=float(radius[i]),rx=float(rx[i]),ry=float(ry[i]),angle=float(ang[i]),score=float(score[i])))
    return result

def detect(field,threshold=.3,min_radius=2.,max_radius=40.,min_roundness=.55):
    """Find circular/elliptical islands in a 2D channel, in input row order."""
    A=np.asarray(field,dtype=np.float32,order='C')
    if A.ndim!=2:raise ValueError('Expected a 2-D texture channel')
    if min_radius<=0 or max_radius<min_radius:raise ValueError('Invalid radius interval')
    if not A.size:return []
    if not np.isfinite(A).all():A=np.nan_to_num(A,nan=0.,posinf=1.,neginf=0.)
    mask=A>=threshold
    if not mask.any() or mask.all():return []
    seeds=_peaks(mask,min_radius,max_radius)
    seeds=seeds[np.argsort(seeds[:,2])]
    theta=np.linspace(0,2*np.pi,48,endpoint=False,dtype=np.float32)
    raw=[]
    for k in range(0,len(seeds),192):
        p=seeds[k:k+192]
        d=_profile(A,threshold,p,theta)
        raw.extend(_fit(p,d,theta,min_radius,max_radius,min_roundness))
    out=[]; bins={}; size=max(4.,max_radius)
    for q in sorted(raw,key=lambda a:-a['score']):
        x=q['x'];y=q['y'];i=int(x//size);j=int(y//size)
        if any((x-a['x'])**2+(y-a['y'])**2<(.65*(q['r']+a['r']))**2
               for u in (i-1,i,i+1) for w in (j-1,j,j+1) for a in bins.get((u,w),())):continue
        bins.setdefault((i,j),[]).append(q)
        out.append(q)
    return sorted(out,key=lambda a:(a['y'],a['x']))


