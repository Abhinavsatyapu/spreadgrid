import numpy as np
from multiprocessing import Pool
from options_bt import grid, SYMS, IS, FINAL
if __name__=="__main__":
    with Pool() as p: res=p.map(grid,[(s,"T",dict(FINAL,fill_through=0.0)) for s in SYMS])
    D=np.array([r[2]["daily"] for r in res]); port=D.sum(0)
    print("touch fills IS",round(port[IS].sum()),"OOS",round(port[~IS].sum()),"names+ OOS",int((D[:,~IS].sum(1)>0).sum()))
