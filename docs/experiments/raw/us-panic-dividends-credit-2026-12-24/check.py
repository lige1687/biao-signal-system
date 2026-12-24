"""Independent lot valuation and decision proof; no reuse of the account functions."""
from inputs import out, here, sha, write, V, stop
import calendar, math, json, pandas as pd, numpy as np
from itertools import product

z=out/'results'
meta=json.loads((out/'inputs.json').read_text())
run=json.loads((z/'run.json').read_text())
assert sha(here/'study.py')==run['algorithm'] and sha(out/'inputs.json')==run['input']
assert sha(here/'release.json')==run['public']
for p,h in meta['files'].items():assert sha(out/p)==h
m=pd.read_csv(out/'prices.csv',parse_dates=['date','fx_date']).set_index('date')
distribution=pd.read_csv(out/'distributions.csv',parse_dates=['ex_date','payable_date'])
a=pd.read_csv(z/'events.csv',parse_dates=['trigger','start','peak','last_paid','recovered'])
w=pd.read_csv(z/'windows.csv',parse_dates=['start','end'])
l=pd.read_csv(z/'ledger.csv',parse_dates=['date'])
s=pd.read_csv(z/'summary.csv')
b=pd.read_csv(z/'bounds.csv',keep_default_na=False)
assert m.index.max()<stop and w.end.max()<stop and l.date.max()<stop
assert (m.fx_date<=m.index).all() and m.index.is_monotonic_increasing
high=m.alt.cummax().clip(lower=meta['initial_high'])
g=m[m.alt<=.8*high].groupby(high).apply(lambda g:g.index.min())
assert sorted(g.tolist())==a.trigger.tolist() and len(a)==4
assert (a.recovered.iloc[:-1].values<a.trigger.iloc[1:].values).all()
def next_trade(t,months):
    q=t.year*12+t.month-1+months
    d=pd.Timestamp(q//12,q%12+1,min(t.day,calendar.monthrange(q//12,q%12+1)[1]))
    return min(m.index[m.index>=d])
for e in a.itertuples():
    assert e.start==min(m.index[m.index>e.trigger])
    pdist=distribution[distribution.payable_date<e.trigger].sort_values('payable_date').tail(8)
    assert ','.join(map(str,pdist.source_row))==e.issuer_rows
    # independent validation of cash proxy flag and the issuer dollar totals
    assert np.isclose(e.recent,sum(pdist.dividend_usd.tail(4)))
    assert np.isclose(e.previous,sum(pdist.dividend_usd.head(4)))
    assert (e.recent>=e.previous)==e.proxy
assert a.recovery.isna().sum()==3 and a.corporate.isna().all()
assert np.allclose(a.recovery.dropna(),[0])
diffs=[];diag=[]
for (year,rate,method),days in l.groupby(['event','rate','method']):
    days=days.set_index('date')
    st=days.index[0];en=days.index[-1]
    assert days.index.equals(m.loc[st:en].index) and en==next_trade(st,18)
    schedule=[next_trade(st,j) for j in range(6 if method=='monthly' else 1)]
    assert list(days.query('order>0').index)==schedule
    lots=[]
    def grow(d1,d2):return math.exp(math.log1p(rate)*(d2-d1).days/365)
    for dt in schedule:
        spend=1000 if dt!=schedule[-1] else 6000*grow(st,dt)-sum(amt*grow(when,dt) for when,amt,_ in lots)
        units=spend/1.001/m.at[dt,'fx']/m.at[dt,'spy']
        lots.append((dt,spend,units))
    div=distribution[(distribution.ex_date>st)&(distribution.ex_date<=en)]
    assert not div[['short_term_capital_gain_usd','long_term_capital_gain_usd']].fillna(0).any().any()
    # Value each lot separately. Subtract distributions on the entry day.
    days_ix=days.index
    cash=np.array([6000*grow(st,t)-sum(amt*grow(dt,t) for dt,amt,n in lots if dt<=t) for t in days_ix])
    assets=m.loc[days_ix]
    val=cash.copy();receivable=np.zeros(len(days));received=np.zeros(len(days))
    for dt,amt,n in lots:
        val+=np.where(days_ix>=dt,n*assets.spy.values*assets.fx.values,0.)
        for x in div.itertuples():
            if x.ex_date<=dt:continue
            receivable+=n*x.dividend_usd*((days_ix>=x.ex_date)&(days_ix<x.payable_date))
            received+=n*x.dividend_usd*(days_ix>=x.payable_date)
    val+=(received+receivable)*assets.fx.values
    diffs.extend([np.max(abs(days.value.values-val)),np.max(abs(receivable-days.due_usd)),np.max(abs(received-days.paid_usd))])
    assert max(diffs)<1e-6
    v=w[(w.event==year)&(w.rate==rate)&(w.method==method)]
    assert len(v)==3
    for x in v.itertuples():
        assert x.end==next_trade(st,x.h)
        sub=np.r_[6000.,val[days_ix<=x.end]]
        assert np.allclose([x.net,x.worst,x.drawdown],[sub[-1]/6000-1,min(sub)/6000-1,min(sub/np.maximum.accumulate(sub))-1],atol=1e-11,rtol=0)
        assert abs(x.fees-sum(t[1] for t in lots)/1001)<1e-8
for (r,h),data in w.groupby(['rate','h']):
    u=data.pivot(index='event',columns='method',values='net')
    assert u.index.tolist()==a.event.tolist()
    assert np.allclose(u.paid_proxy,u.direct)
    for name,v in u.items():
        actual=s[(s.subset=='all')&(s.rate==r)&(s.h==h)&(s.method==name)].iloc[0]
        assert np.allclose([actual.avg,actual.sd,actual.win,actual.avg_diff],[v.mean(),v.std(),(v>0).mean(),(v-u.monthly).mean()])
    for row in b[(b.rate==r)&(b.h==h)].itertuples():
        kept=u.drop(int(row.omit)) if row.omit!='none' else u
        cap=kept[['direct','monthly']].copy()
        if row.scenario!='unrestricted' and 2001 in kept.index:cap.at[2001,'direct']=cap.at[2001,'monthly']
        assert np.allclose([row.high,row.low],[cap.max(axis=1).mean(),cap.min(axis=1).mean()])
    for subset in ['all','no2008','no2020']:
        sub=u if subset=='all' else u.drop(int(subset[2:]))
        deltas=(sub.direct-sub.monthly).values
        # Exact sign flip and event bootstrap. Descriptive, no population confidence claim.
        sims=np.array([np.mean(deltas*sign) for sign in product([-1,1],repeat=len(deltas))])
        boot=[np.mean(q) for q in product(deltas,repeat=len(deltas))]
        diag.append(dict(rate=r,h=h,subset=subset,observed=deltas.mean(),two_sided=(np.abs(sims)>=abs(deltas.mean())-1e-12).mean(),
                         empirical_lo=np.quantile(boot,.025),empirical_hi=np.quantile(boot,.975)))
    removed=u.drop(2008)
    assert (removed.direct>removed.monthly).all()
    assert (u.direct>u.monthly).sum()==3
maps=pd.read_csv(z/'maps.csv');joint=pd.read_csv(z/'joint.csv')
assert (maps.query("scenario=='unrestricted'").groupby(['rate','h']).size()==16).all()
assert not maps.survives.any() and not joint.survives.any()
# Only an auxiliary rotation check: the project evaluator trades a reusable daily allocation,
# not a six-installment deposit. Never pass its returns off as cash-ledger performance.
folds=V.build_purged_walk_forward_folds(m.index,train_min_days=756,test_days=252,purge_days=390)
assert all(f.train_end<f.purge_end<f.test_start for f in folds)
fund_return=((m.spy+distribution.set_index('ex_date').dividend_usd.reindex(m.index,fill_value=0))*m.fx/(m.spy*m.fx).shift()-1).dropna()
weight=pd.Series(0.,index=m.index)
for e in a.itertuples():
    end=next_trade(e.start,12)
    weight.loc[e.trigger:m.index[m.index.get_loc(end)-2]]=float(e.proxy)
g=V.run_institutional_validation_gate(family='us-panic-dividends-credit',asset_returns=fund_return,
    weights=weight.shift(1).fillna(0.),bench_close=m.spy*m.fx,n_trials=1,rule_payload='diagnostic of the observable fund proxy only',unlock_holdout=False,n_shifts=500)
extra=V.evaluate_investor_six_rulers(economic_rationale_cn='只检查基金分红不降是否排除恐慌后继续下跌，非账户。',asset_returns=fund_return,target_weights=weight,cost_one_way=.001,n_shifts=500,purpose='opportunity')
assert g['vault'] is None
pd.DataFrame(diag).to_csv(z/'uncertainty.csv',index=False,mode='x')
write(z/'review.json',dict(check_sha=sha(here/'check.py'),max_abs_error=max(diffs),events=len(a),windows=len(w),rows=len(l),unknown_cases=int(a.recovery.isna().sum()),
    full_controlled_maps=len(joint),valid_maps=int(joint.survives.sum()),folds=len(folds),gate=g['verdict'],gate_timing=g['timing_test'],
    aux=extra['verdict'],note='Diagnostic only. Repeated capital and mechanical exit differ from event cash paths. No production decision or holdout.'))
