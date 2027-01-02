import sys; sys.path.insert(0,'score')
from datetime import date, datetime, timedelta, time as clock
import pandas as pd, update as u
from strategy import add_indicators, decide
names=list(u.universe()); frames=u.download(names)
NY=u.NEW_YORK; days=sorted({d.date() for d in frames['AAPL'].index})[-8:]
print('days',days)
e=u.premarket(names, days[-1]); print('premarket quotes on',days[-1],len(e),{k:e[k] for k in ('AAPL','NVDA','XOM') if k in e})
print('premarket on weekend', len(u.premarket(['AAPL','NVDA'], datetime.now(NY).date())), 'phase now', u.phase(datetime.now(NY)))
bars=u.intraday(names, days[0]-timedelta(days=30), days[-1], '15m'); print('bars',len(bars), bars['AAPL'].index[0], bars['AAPL'].index[-1])
sample={s:bars[s] for s in u.SAMPLE if s in bars}
rows=[]
for day in days[-6:]:
    for h,m in [(10,1),(11,16),(12,31),(13,46),(15,14)]:
        now=datetime(day.year,day.month,day.day,h,m,tzinfo=NY)
        share=u.share_of_day(now,{s:b[b.index.date<=day] for s,b in sample.items()},frames)
        curve=u.share_by_curve(h*60+m); R=[]
        for s in names:
            if s not in frames or s not in bars: continue
            f=frames[s]; f=f[f.index.date<=day]
            if len(f)<260 or f.index[-1].date()!=day: continue
            b=bars[s]; b=b[(b.index.date==day)]; t=b.index.hour*60+b.index.minute; now_m=h*60+m
            part=pd.Series(((now_m-t)/15),index=b.index).clip(0,1); b2=b[part.to_numpy()>0]
            if b2.empty: continue
            vol=float((b['Volume']*part).sum()); g=f.copy(); g['Volume']=g['Volume'].astype(float)
            full=f['Volume'].iloc[-1]
            # price at that moment: last finished 15m close
            fin=b[part.to_numpy()>=1]; px=float(fin['Close'].iloc[-1]) if len(fin) else float(b2['Close'].iloc[0])
            g.iloc[-1,g.columns.get_loc('Close')]=px; g.iloc[-1,g.columns.get_loc('Volume')]=vol
            fd=add_indicators(f).iloc[-1]; raw=add_indicators(g).iloc[-1]; pr=add_indicators(u.project(g,day,share)).iloc[-1]
            R.append((fd['rvol'],pr['rvol'],raw['rvol'],decide(fd['score']),decide(pr['score']),decide(raw['score'])))
        d=pd.DataFrame(R,columns=['fr','pr','rr','fd','pd','rd'])
        rows.append((f'{h}:{m:02}',share,curve,len(d),(d.pr/d.fr).median(),((d.fr>=1.2)==(d.pr>=1.2)).mean(),((d.fr>=1.2)==(d.rr>=1.2)).mean(),(d.fd==d.pd).mean(),(d.fd==d.rd).mean(),(d.fd=='buy').sum(),(d.pd=='buy').sum(),(d.rd=='buy').sum(),((d.fd=='buy')&(d.pd=='buy')).sum()))
t=pd.DataFrame(rows,columns='time share curve n rvol_ratio rvol_ok_projected rvol_ok_raw decision_projected decision_raw buy_final buy_projected buy_raw buy_both'.split())
pd.set_option('display.width',250); pd.set_option('display.max_columns',20)
print(t.groupby('time').mean(numeric_only=True).round(3).to_string())
