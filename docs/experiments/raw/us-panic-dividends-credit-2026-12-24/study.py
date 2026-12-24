"""Fixed event ledger. Use the two feasible allocations; never fit a signal to later returns."""
from inputs import here, out, sha, write, partition, stop, V
import itertools, json, numpy as np, pandas as pd
from decimal import Decimal

fee=.001
capital=6000.
meta=json.loads((out/'inputs.json').read_text())
assert all(sha(out/k)==v for k,v in meta['files'].items())
assert meta['protocol']==sha(here/'protocol.md')
m=pd.read_csv(out/'prices.csv',index_col=0,parse_dates=['date','fx_date'])
d=pd.read_csv(out/'distributions.csv',index_col=0,parse_dates=['ex_date','payable_date'])
d['cash']=d[['dividend_usd','short_term_capital_gain_usd','long_term_capital_gain_usd']].fillna(0).sum(axis=1)
assert m.index.max()<stop and d.index.max()<stop and d.payable_date.dropna().max()<stop
release=json.loads((here/'release.json').read_text())['observed']
split=partition(m.index)
dest=out/'results'
def at(day,months=0):
    k=m.index.searchsorted(day+pd.DateOffset(months=months))
    return m.index[k] if k<len(m) else pd.NaT

def signal(t):
    visible=d[d.payable_date<t].tail(8)
    quarters=visible.index.to_period('Q').asi8
    assert len(quarters)==8 and (np.diff(quarters)==1).all()
    # Issuer sheet row 9211 repeats the ex date as pay date before the record date.
    # Its exact day is suspect. The adjacent quarter was already paid by the 2008 decision.
    odd=visible[visible.index>=visible.payable_date]
    if not odd.empty:
        assert odd.source_row.tolist()==[9211] and t>pd.Timestamp('2006-10-31')
        assert visible.index[0]==pd.Timestamp('2006-06-16') and visible.payable_date.iloc[1]<t
    assert (visible.index<t).all()
    current=visible.dividend_usd.iloc[4:].sum()
    previous=visible.dividend_usd.iloc[:4].sum()
    proxy=int(current>=previous)
    assert (visible.vendor.iloc[4:].sum()>=visible.vendor.iloc[:4].sum())==bool(proxy)
    rec=dict(issuer_rows=','.join(map(str,visible.source_row)),last_paid=visible.payable_date.max(),
             recent=current,previous=previous,cash_growth=current/previous-1,proxy=proxy,corporate=None,
             release=None,spread=None,earlier_spread=None,recovery=None)
    # One identified edition. No fill for absent weeks, no mapping from today’s series.
    day=pd.Timestamp(release['release_date'])
    if 0 < (t-day).days <= 7:
        assert release['status']=='verified' and release['weekly_columns_one_based']==[6,7]
        assert pd.Timestamp(release['week_ending'][0])<day<t
        for row in ['Aaa','Baa']:
            assert round(sum(map(Decimal,release[row][:5]))/5,2)==Decimal(release[row][5])
        a,b=[Decimal(release['Baa'][j])-Decimal(release['Aaa'][j]) for j in [5,6]]
        rec.update(release=day,spread=float(a),earlier_spread=float(b),recovery=int(a<b))
    return rec

def find_events():
    peak=meta['initial_high'];pday=pd.Timestamp(meta['initial_date'])
    blocked=False; end=pd.Timestamp.min;events=[]
    for t,p in m['index'].items():
        if p>=peak:
            peak=p;pday=t
            if blocked:events[-1]['recovered']=t
            blocked=False
        elif not blocked and t>end and p<=.8*peak:
            start=m.index[m.index.get_loc(t)+1]
            events.append(dict(event=t.year,peak=pday,peak_close=peak,trigger=t,trigger_close=p,drop=p/peak-1,
                               start=start,recovered=pd.NaT,**signal(t)))
            blocked=True;end=at(start,18)
    for e in events:
        z=m['index'].loc[e['trigger']:e['recovered'] if pd.notna(e['recovered']) else m.index[-1]]
        e.update(low=z.idxmin(),cycle_loss=z.min()/e['peak_close']-1)
    return events

def account(start,kind,rate):
    """Cash at entry; distribution right arises before that day's close order."""
    buys=[at(start,j) for j in range(6 if kind=='monthly' else 1)]
    endpoint=at(start,18)
    dates=m.loc[start:endpoint if pd.notna(endpoint) else m.index[-1]]
    assert buys[-1]<=dates.index.max()
    units=0.;rmb=capital;cost=interest=0.;last=start
    paid=due=0.;payments=[];rows=[]
    for t,data in dates.iterrows():
        inc=rmb*((1+rate)**((t-last).days/365.)-1)
        interest+=inc;rmb+=inc
        if t in d.index:
            right=units*d.at[t,'cash'];due+=right
            payments.append((d.at[t,'payable_date'],right))
        matured=sum(v for dt,v in payments if last<dt<=t)
        paid+=matured;due-=matured
        amount=0.
        if t in buys:
            amount=rmb if t==buys[-1] else capital/6.
            units+=amount/((1+fee)*data.spy*data.fx)
            cost+=amount*fee/(1+fee)
            rmb-=amount
        assert min(rmb,paid,due)>-1e-8
        holding=units*data.spy*data.fx
        value=rmb+holding+(paid+due)*data.fx
        rows.append((t,rmb,amount,units,cost,interest,paid,due,holding,value))
        last=t
    z=pd.DataFrame(rows,columns='date rmb order units fees interest paid_usd due_usd holding value'.split()).set_index('date')
    assert abs(z.order.sum()-capital-interest)<1e-7 and abs(z.iloc[-1].rmb)<1e-8
    return z

def score(e,z,h,rate,kind):
    start=e['start'];end=at(start,h)
    if pd.isna(end):return None
    v=z.loc[:end]; w=v.value/capital
    value=w.iloc[-1]
    base=v.iloc[-1]
    segment='development' if e['trigger'] in split.dev_dates and end in split.dev_dates else (
        'validation' if e['trigger'] in split.val_dates and end in split.val_dates else 'boundary')
    return dict(event=e['event'],rate=rate,method=kind,h=h,segment=segment,start=start,end=end,net=value-1,
                exit_net=value-1-fee*base.holding/capital,worst=min(0,w.min()-1),low=w.idxmin(),
                drawdown=(w/w.cummax().clip(lower=1)-1).min(),terminal=base.value,fees=base.fees,
                interest=base.interest,cash_divs=(base.paid_usd+base.due_usd)*m.at[end,'fx'],
                orders=int(v.order.gt(0).sum()),exposure=(v.holding/v.value).mean(),
                prior_peak=w.loc[:at(start,5)].max()-1)

def stats(g,name):
    return dict(method=name,N=len(g),avg=g.net.mean(),sd=g.net.std(),worst=g.worst.min(),
        drawdown=g.drawdown.min(),win=g.net.gt(0).mean(),avg_diff=g.minus_monthly.mean(),
        wins_vs_monthly=int(g.minus_monthly.gt(1e-10).sum()),losses_vs_monthly=int(g.minus_monthly.lt(-1e-10).sum()),
        vs_direct=g.minus_direct.mean(),missed=int(g.missed.sum()),any_shortfall=int(g.minus_direct.lt(-1e-10).sum()),
        liquidate=g.exit_net.mean(),mean_exposure=g.exposure.mean(),orders=g.orders.sum(),avg_interest=g.interest.mean())

def research():
    dest.mkdir()
    events=find_events()
    assert all(at(e['start'],18)<f['trigger'] for e,f in zip(events,events[1:]))
    records=[];ledgers=[]
    for e in events:
        for rate in (0.,.018):
            paths={k:account(e['start'],k,rate) for k in ['monthly','direct']}
            for k,v in paths.items():
                ledgers.append(v.assign(event=e['event'],method=k,rate=rate))
            for h in (6,12,18):
                scored={k:score(e,v,h,rate,k) for k,v in paths.items()}
                if scored['monthly'] is None:continue
                scored['paid_proxy']=dict(scored['direct' if e['proxy'] else 'monthly'],method='paid_proxy')
                for k,r in scored.items():
                    a=scored['direct']['net'];b=scored['monthly']['net']
                    r.update(minus_direct=r['net']-a,minus_monthly=r['net']-b,
                             missed=bool(a>0 and a-r['net']>1e-10))
                    records.append(r)
    pd.DataFrame(events).to_csv(dest/'events.csv',index=False)
    pd.concat(ledgers).to_csv(dest/'ledger.csv')
    detail=pd.DataFrame(records)
    detail.to_csv(dest/'windows.csv',index=False)
    sums=[]; bounds=[]; perms=[]; allbits=[]
    for (rate,h),part in detail.groupby(['rate','h']):
        for tag,sub in [('all',part),*list(part.groupby('segment'))]:
            for k,g in sub.groupby('method'):
                sums.append(dict(rate=rate,h=h,subset=tag,**stats(g,k)))
        rates=part.pivot(index='event',columns='method',values='net').sort_index()
        a=rates.direct.values;b=rates.monthly.values;delta=a-b
        flags=np.array([e['proxy'] for e in events if e['event'] in rates.index])
        known=[e['recovery'] for e in events if e['event'] in rates.index]
        assert np.allclose(np.where(flags,a,b),rates.paid_proxy)
        masks=np.array(list(itertools.product([0,1],repeat=len(a))))
        credit=np.array([c for c in masks if all(x is None or x==y for x,y in zip(known,c))])
        # Independent check even with both data gaps: all possible action maps; common credit truths for C and both.
        subsets=[('none',np.ones(len(a),dtype=bool))]+[(str(k),rates.index!=k) for k in rates.index]
        for scenario,bits in [('unrestricted',masks),('credit_only',credit),('paid_and_credit',credit*flags)]:
            q=b+bits*delta
            worst=np.full(len(q),np.inf)
            for omit,ix in subsets:
                vals=q[:,ix].mean(axis=1)
                adv=vals-np.maximum(a[ix].mean(),b[ix].mean())
                worst=np.minimum(worst,adv)
                against_credit=(q[:,ix]-(b+credit*delta)[:,ix]).mean(axis=1) if scenario=='paid_and_credit' else None
                bounds.append(dict(h=h,rate=rate,scenario=scenario,omit=omit,n=int(ix.sum()),low=vals.min(),high=vals.max(),
                    best_vs_direct=vals.max()-a[ix].mean(),best_vs_monthly=vals.max()-b[ix].mean(),
                    best_vs_paid=vals.max()-rates.paid_proxy.values[ix].mean(),
                    best_vs_credit=against_credit.max() if against_credit is not None else None,
                    direct=a[ix].mean(),monthly=b[ix].mean(),paid_proxy=rates.paid_proxy.values[ix].mean()))
            for i,bit in enumerate(bits):
                allbits.append(dict(h=h,rate=rate,scenario=scenario,direct_flags=''.join(map(str,bit)),min_adv=worst[i],
                                    survives=bool(worst[i]>1e-10),avg=q[i].mean()))
        # Exhaust the joint completions, even treating all unknown corporate observations as freely chosen.
        for divtype,eligible in [('true_dividend_unknown',masks),('paid_proxy',flags[None,:])]:
            for bm in eligible:
                for cm in credit:
                    bmret=b+bm*delta;cmret=b+cm*delta;mix=b+(bm*cm)*delta
                    worst=min((mix[ix].mean()-max(u[ix].mean() for u in [a,b,bmret,cmret])) for _,ix in subsets)
                    perms.append(dict(h=h,rate=rate,signal=divtype,divs=''.join(map(str,bm)),credit=''.join(map(str,cm)),
                        both=''.join(map(str,bm*cm)),avg=mix.mean(),vs_direct=(mix-a).mean(),vs_monthly=(mix-b).mean(),
                        vs_div=(mix-bmret).mean(),vs_credit=(mix-cmret).mean(),min_adv=worst,survives=bool(worst>1e-10)))
        perm=masks[masks.sum(axis=1)==flags.sum()]
        # Exact timing shuffle: holds fixed how many crises get each cash schedule.
        shuffled=(perm*delta).mean(axis=1)
        actual=(flags*delta).mean()
        sums.append(dict(rate=rate,h=h,subset='schedule_check',method='paid_proxy',N=len(perm),
            avg_diff=actual,vs_equal_schedule=actual-delta.mean()*flags.mean(),
            fraction_as_good=np.mean(shuffled>=actual-1e-10)))
    for f,items in [('summary',sums),('bounds',bounds),('maps',allbits),('joint',perms)]:
        pd.DataFrame(items).to_csv(dest/(f+'.csv'),index=False)
    write(dest/'run.json',dict(events=len(events),algorithm=sha(here/'study.py'),input=sha(out/'inputs.json'),
       public=sha(here/'release.json'),protocol=sha(here/'protocol.md'),no_lookahead=True,
       requested='issuer corporate totals',observed='paid fund distributions only',entry='next session close',
       unavailable='corporate first editions and 3 dated credit studies, no imputed returns'))
if __name__=='__main__':research()
