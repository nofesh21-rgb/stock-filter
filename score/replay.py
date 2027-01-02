import sys; sys.path.insert(0,'score')
from datetime import date, datetime, timedelta, time as clock
import pandas as pd, update as u
from strategy import add_indicators, decide
names=list(u.universe()); frames=u.download(names)
NY=u.NEW_YORK; allday=sorted({d.date() for d in frames['AAPL'].index}); days=[d for d in allday if date(2026,12,1)<=d<=date(2026,12,18)][::2]
print('days',days)
bars=u.intraday(names, allday[-1]-timedelta(days=58), allday[-1], '15m'); print('bars',len(bars), bars['AAPL'].index[0])
rows=[]
for day in days:
    past={s:b[(b.index.date<=day)&(b.index.date>day-timedelta(days=30))] for s,b in bars.items()}
    for h,m in [(10,1),(11,16),(12,31),(13,46),(15,14)]:
        now=datetime(day.year,day.month,day.day,h,m,tzinfo=NY); M=h*60+m
        # today's running bar must hold only what had traded by then
        cut={}
        for s,b in past.items():
            b=b.copy(); b['Volume']=b['Volume'].astype(float); tod=b.index.date==day; begin=b.index.hour*60+b.index.minute
            part=((M-begin)/15).to_numpy().clip(0,1); part[~tod]=1; b['Volume']*=part; cut[s]=b[(part>0)]
        fr={s:f[f.index.date<=day] for s,f in frames.items()}
        est=u.full_day_volume(now,cut,{s:f.iloc[:-1] for s,f in fr.items()}); R=[]
        for s in est:
            f=fr[s]
            if len(f)<260 or f.index[-1].date()!=day: continue
            b=cut[s]; b=b[b.index.date==day]; fin=b[(b.index.hour*60+b.index.minute+15)<=M]
            if fin.empty: continue
            g=f.copy(); g.iloc[-1,g.columns.get_loc('Close')]=float(fin['Close'].iloc[-1])
            fd=add_indicators(f).iloc[-1]; raw=add_indicators(u.with_volume(g,b['Volume'].sum())).iloc[-1]; pr=add_indicators(u.with_volume(g,est[s])).iloc[-1]
            R.append((fd['rvol'],pr['rvol'],raw['rvol'],decide(fd['score']),decide(pr['score']),decide(raw['score'])))
        d=pd.DataFrame(R,columns=['fr','pr','rr','fd','pd','rd']); F=d.fr>=1.2; P=d.pr>=1.2; W=d.rr>=1.2
        rows.append((f'{h}:{m:02}',len(d),(d.pr/d.fr).median(),F.mean(),(F==P).mean(),(F==W).mean(),(F&P).sum()/max(P.sum(),1),(F&P).sum()/max(F.sum(),1),(d.fd==d.pd).mean(),(d.fd==d.rd).mean(),(d.fd=='buy').sum(),(d.pd=='buy').sum(),(d.rd=='buy').sum(),((d.fd=='buy')&(d.pd=='buy')).sum(),((d.fd=='buy')&(d.rd=='buy')).sum()))
t=pd.DataFrame(rows,columns='time n ratio base ok_est ok_raw precision recall dec_est dec_raw buy_final buy_est buy_raw both_est both_raw'.split())
pd.set_option('display.width',250); pd.set_option('display.max_columns',20)
print(t.groupby('time').mean(numeric_only=True).round(3).to_string())
