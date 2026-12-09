"""Compute exact extrema for static interval constraints."""
def floor_grid(x,g,r):return r+(x-r)//g*g
def ceil_grid(x,g,r):return r-((r-x)//g)*g
def nearest(x,lo,hi,g,r):
    return min((min(hi,max(lo,floor_grid(x,g,r))),min(hi,max(lo,ceil_grid(x,g,r)))),key=lambda v:(abs(v-x),v))

def exact_grid_extrema(rect,anchor,grid,budget):
    g=grid['step'];rx=grid['x_residue'];ry=grid['y_residue'];ax,ay=anchor
    lx,ly,ux,uy=rect
    lx,ux=ceil_grid(lx,g,rx),floor_grid(ux,g,rx)
    ly,uy=ceil_grid(ly,g,ry),floor_grid(uy,g,ry)
    if lx>ux or ly>uy:return None
    nx,ny=nearest(ax,lx,ux,g,rx),nearest(ay,ly,uy,g,ry)
    if abs(nx-ax)+abs(ny-ay)>budget:return None
    dx=abs(nx-ax);dy=abs(ny-ay)
    xmin=max(lx,ceil_grid(ax-budget+dy,g,rx));xmax=min(ux,floor_grid(ax+budget-dy,g,rx))
    ymin=max(ly,ceil_grid(ay-budget+dx,g,ry));ymax=min(uy,floor_grid(ay+budget-dx,g,ry))
    witnesses={'xmin':[xmin,ny],'xmax':[xmax,ny],'ymin':[nx,ymin],'ymax':[nx,ymax]}
    for x,y in witnesses.values():
        assert lx<=x<=ux and ly<=y<=uy and (x-rx)%g==0 and (y-ry)%g==0
        assert abs(x-ax)+abs(y-ay)<=budget
    return dict(origin_bbox=[xmin,ymin,xmax,ymax],extremum_witnesses=witnesses,
        nearest_other_axis=[nx,ny],proof='Each x bound uses nearest feasible y grid coordinate; y bounds use nearest x, leaving maximal L1 budget on the extremized axis.')

