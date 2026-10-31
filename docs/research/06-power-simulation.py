# Monte Carlo: how long until a forecaster with a modest real edge passes a
# dependence-aware (Newey-West) one-sided test on overlapping 12-session outcomes.
import random, math, statistics, sys
random.seed(7)
SIG = 0.009          # daily vol
H = 12               # horizon in sessions
COST = 0.0089        # round-trip cost (2-tola bar)
DAYS_PER_MONTH = 26  # Mon-Sat sessions

def norm_cdf(x): return 0.5*(1+math.erf(x/math.sqrt(2)))

def run(noise_mult, months, alpha_z, nruns=300):
    n_days = months*DAYS_PER_MONTH
    hits = 0; skills=[]
    for _ in range(nruns):
        r = [random.gauss(0, SIG) for _ in range(n_days+H)]
        # future H-day return for each day
        cum=[0.0]
        for x in r: cum.append(cum[-1]+x)
        d=[]; bs=[]; bc=[]
        sdR = SIG*math.sqrt(H)
        sdN = noise_mult*sdR
        p_clim = 1-norm_cdf(COST/sdR)
        for t in range(n_days):
            R = cum[t+H]-cum[t]
            E = 1.0 if R > COST else 0.0
            s = R + random.gauss(0, sdN)
            # calibrated P(R>COST | s): R|s ~ N(k s, v)
            k = sdR**2/(sdR**2+sdN**2); v = sdR**2*sdN**2/(sdR**2+sdN**2)
            p = 1-norm_cdf((COST-k*s)/math.sqrt(v))
            bf=(p-E)**2; bcl=(p_clim-E)**2
            d.append(bcl-bf); bs.append(bf); bc.append(bcl)
        m = statistics.fmean(d)
        skills.append(1-statistics.fmean(bs)/statistics.fmean(bc))
        # Newey-West variance with lag H-1
        n=len(d); dm=[x-m for x in d]
        g0=sum(x*x for x in dm)/n; s2=g0
        for L in range(1,H):
            gL=sum(dm[i]*dm[i-L] for i in range(L,n))/n
            s2+=2*(1-L/H)*gL
        se=math.sqrt(max(s2,1e-18)/n)
        if m/se > alpha_z: hits+=1
    return hits/nruns, statistics.fmean(skills)

noise = float(sys.argv[1]); 
for months in (6,12,18,24,36):
    p1,sk = run(noise, months, 2.326)   # one-sided 1%
    p5,_  = run(noise, months, 1.645)   # one-sided 5%
    print(f"noise={noise} months={months:2d} BrierSkill~{sk:.3f} power@1%={p1:.2f} power@5%={p5:.2f}", flush=True)
