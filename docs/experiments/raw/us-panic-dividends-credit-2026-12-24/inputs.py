"""Run from repo root. Only pre-cutoff projections, all immutable snapshots external."""
from pathlib import Path
import csv, os, json, hashlib
import pandas as pd
import numpy as np
from lei_signal.strategy_lab import validation as V

here=Path(__file__).resolve().parent
def sha(f): return hashlib.sha256(f.read_bytes()).hexdigest()
def write(p,o):
    with p.open('x') as f:json.dump(o,f,default=str,ensure_ascii=False,indent=2,allow_nan=False)
assert sha(here/'protocol.md')==(here/'freeze.sha256').read_text().split()[0]
store=json.loads((here/'storage.json').read_text())
root=Path(store['output'])
assert root.stat().st_dev==store['external_device']!=here.stat().st_dev
out=root/os.getenv('RUN','primary')
assert out.parent==root and out.name not in ('.','..')
stop=pd.Timestamp('2024-01-01')
min_date=pd.Timestamp('1995-01-01')
def read(f,dt,cols,extra=()):
    v=pd.read_parquet(f,columns=[dt]+cols,filters=[(dt,'<',stop),*extra])
    if dt in v:v=v.set_index(dt)
    v=v.sort_index()
    assert v.index.max()<stop and v.index.is_unique
    return v
def partition(index):
    s=V.build_four_way_split(index,val_years=7,purge_days=0,embargo_days=20,holdout_start='2024-01-01',unlock_holdout=False)
    assert s.holdout_dates.empty and not s.holdout_unlocked
    return s
def prepare():
    out.mkdir()
    ext=root.parents[2]
    home=Path.home()/'.lei_signal_lab'
    idx=home/'cache/timing/^GSPC.parquet'
    alt=home/'backtest_pool_us/^GSPC.bars.parquet'
    fund=ext/'rc-us-cn-fcf-cash-profitability-data/us_etfs_fcf_benchmarks.parquet'
    fxf=home/'cache/cn_macro_credit_liquidity/global_rates_fx.parquet'
    div,=ext.glob('etf-return-chain-20261031/*/result/us/spy-issuer-distributions.csv')
    prices=read(idx,'Date',['close']).close.dropna()
    init=prices.loc[prices.index<min_date]
    ix=prices.loc[min_date:]
    cross=read(alt,'Date',['close'],[('Date','>=',min_date)]).close
    sp=read(fund,'period_end',['close_unadj','stock_splits','dividends','capital_gains'],[('symbol','=','SPY')])
    fx=read(fxf,'date',['usd_cny'],[('date','>=',min_date)]).usd_cny.dropna()
    assert sp.stock_splits.eq(0).all() and sp.capital_gains.eq(0).all()
    assert ix.index.equals(sp.loc[min_date:].index)
    with div.open() as f:
        ds=[{k:x[k] for k in ('source_row','ex_date','payable_date','dividend_usd','short_term_capital_gain_usd','long_term_capital_gain_usd')} for x in csv.DictReader(f) if x['ticker']=='SPY' and x['ex_date']<'2024-01-01']
    d=pd.DataFrame(ds).sort_values('ex_date')
    d['payable_date']=d.payable_date.where(d.payable_date<'2024-01-01','')
    d.index=pd.to_datetime(d.pop('ex_date'))
    assert d.index.is_unique and d.index.equals(sp.index[sp.dividends>0])
    d['vendor']=sp.dividends
    d['difference']=d.dividend_usd.astype(float)-d.vendor
    d.to_csv(out/'distributions.csv')
    x=pd.DataFrame(dict(index=ix,alt=cross.reindex(ix.index),spy=sp.close_unadj.reindex(ix.index)))
    x['fx_date']=pd.Series(fx.index,index=fx.index).reindex(x.index,method='ffill',tolerance=pd.Timedelta(days=14))
    x['fx']=fx.reindex(x.index,method='ffill',tolerance=pd.Timedelta(days=14))
    assert (x.drop(columns=['alt','fx_date'])>0).all().all() and (x.fx_date<=x.index).all()
    assert x.spy.pct_change().abs().max()<.2 and x.fx.pct_change().abs().max()<.1
    x.index.name='date'
    x.to_csv(out/'prices.csv')
    audit={}
    for path,ts,col in [('cache/macro_context/fred_BAMLH0A0HYM2','__index_level_0__','BAMLH0A0HYM2'),('research_ext_data_r5/fred_dbaa','observation_date','baa'),('research_ext_data_r5/fred_daaa','observation_date','aaa')]:
        series=read(home/(path+'.parquet'),ts,[col])[col].dropna()
        audit[col]=[str(series.index.min().date()),str(series.index.max().date()),len(series),'no prior editions, coverage only']
    bounds=partition(x.index)
    cuts=(ix/ix.cummax().clip(lower=init.max())<=.8)
    altcuts=cross/cross.cummax().clip(lower=init.max())<=.8
    diff=cuts.ne(altcuts.reindex(cuts.index))
    assert not diff.any(),str(diff[diff].index[:5])
    def span(s):return [str(s.index.min().date()),str(s.index.max().date()),len(s)]
    indexes=[idx,alt,fund,fxf,div]
    refs=json.loads(Path('docs/research/current-standards.json').read_text())['standards']
    write(out/'inputs.json',dict(files={p.name:sha(p) for p in (out/'distributions.csv',out/'prices.csv')},sources=list(map(str,indexes)),
      initial_high=init.max(),initial_date=str(init.idxmax().date()),source_coverage=dict(index=span(prices),spy=span(sp),fx=span(fx),div=span(d)),credit_inventory=audit,split=bounds.summary,cutoff_exclusive='2024-01-01',max_fx_age_days=int((x.index-x.fx_date).dt.days.max()),index_disagreements=int(diff.sum()),distribution_disagreements=d.index[d.difference.abs()>.0005].strftime('%Y-%m-%d').tolist(),
      standards={k:[v['version'],sha(Path(v['path']))] for k,v in refs.items()},validation=sha(Path(V.__file__)),protocol=sha(here/'protocol.md'),prepare=sha(here/'inputs.py')))
if __name__=='__main__':prepare()
