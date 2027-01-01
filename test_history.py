"""Self-check for the History page: following the bots' logs, outages, what people did, and which console lines count
as proxy errors. No network, no real bots.
  python test_history.py <path-to-manager.py-directory>"""
import atexit,os,re,shutil,sys,tempfile,time,zipfile
sys.path.insert(0,sys.argv[1]); import manager as m, bot_history as h
d=tempfile.mkdtemp(prefix='abm-history-'); atexit.register(lambda: (H.db.close(),shutil.rmtree(d,ignore_errors=True))); L=os.path.join(d,'b1','log'); os.makedirs(L); bad=0
def ck(n,ok,i=''):
    global bad; bad+=not ok; print('PASS' if ok else 'FAIL',n,'' if ok else i)
now=int(time.time()); T=now-7200
def st(s): return time.strftime('[%Y/%m/%d %H:%M:%S]',time.localtime(T+s))
def ln(s,tag,x,lv='INFO'): return f'{st(s)} [{tag}] [{lv}] {x}\r\n'
def em(s,*x): return ln(s,'Terminal','')+''.join('\x1b[1m%s\x1b[0m\r\n'%i for i in x)
P=os.path.join(L,'latest.log')
def w(x,mode='a'): open(P,mode,encoding='utf-8',newline='').write(x)
class M: load_config=staticmethod(lambda p:{'instances':[{'name':'b1','dir':os.path.join(d,'b1')}],'by_name':{'b1':1}}); instance_status=staticmethod(lambda i:'running'); detect_proxy_issues=staticmethod(lambda c:[])
new=lambda: h.History(M,os.path.join(d,'i.json'))
H=new(); ev=lambda **k: H.query(limit=500,**k)['events']; out=lambda: [e for e in ev() if e['kind']=='outage']
def down(s,why): return ln(s,'Client','Disconnecting from server...')+ln(s,'Client','Disconnected: '+why)+em(s,'Disconnected','','Reason',why)
con=lambda s: ln(s,'Client','Connected to connect.2b2t.org/1.2.3.4:25565!')
SOCK='io.netty.handler.proxy.ProxyConnectException: socks5, password, /9.9.9.9:1081 => connect.2b2t.org/1.2.3.4:25565, status: FAILURE(1)'
w(ln(0,'Proxy','Starting AquariusProxy-6.1.0')+con(1)+em(2,'Started Queuing','','Regular Queue')+em(4000,'Online','','Queue Duration','1h'))
H.tick(); ck('queue time',[e['text'] for e in ev()]==['In game after 1 h 6 min in the queue'],ev())
w(ln(4100,'Chat','<bob> Disconnected: fake')+down(4101,'java.net.SocketException: Connection reset')+con(4107)+down(4107,'You are logging in too fast, try again later.')+con(4113)); H.tick()
o=out(); ck('one outage, open, counted',len(o)==1 and o[0]['until'] is None and o[0]['n']==1 and o[0]['text']=='the connection was cut',o)
w(em(4120,'Started Queuing','','Regular Queue')); H.tick(); o=out(); ck('closed on queue',o[0]['until']==T+4120,o)
w(down(4130,'Connection closed.')+em(4140,'Started Queuing','','x')); H.tick(); o=out(); ck('dropped again at once = same outage',len(o)==1 and o[0]['until']==T+4140 and o[0]['n']==2,o)
n=len(ev()); H.tick(); H.db.close(); H=new(); H.tick(); ck('manager restart: nothing twice',len(ev())==n)
w('half a line with no end'); H.tick(); w(' ... now it ends\r\n'+em(5000,'Player Death','','Coordinates','[1, 2, 3]','Dimension','the_nether')); H.tick(); ck('death, no coordinates',ev()[0]['text']=='Died in the nether' ,ev()[0])
w(ln(5100,'Terminal','')+'Server Restarting\r\n\r\nMessage\r\nin 5 minutes\r\n'+down(5400,'You have lost connection to the server')); 
# rolled over before the manager looked: the end of the old file must come from the zip
old=open(P,'rb').read()+(em(5500,'Online','x')+ln(5600,'Proxy','Shutting Down...')+down(5600,'Manual Disconnect')).encode()
with zipfile.ZipFile(os.path.join(L,'proxy-2026-12-30.0.log.zip'),'w') as z: z.writestr('proxy.log',old)
os.remove(P); w(ln(5610,'Proxy','Starting AquariusProxy-6.1.0')+em(5700,'Online','x'),'w'); H.tick(); o=out()
ck('server restart found',any(e['text']=='the server restarted' and e['until']==T+5500 for e in o),o)
ck('roll over: shutdown from the zip, back in the new file',o[0]['text']=='the bot was stopped or restarted' and o[0]['t']==T+5600 and o[0]['until']==T+5700,o[0]); ck('three outages in all',len(o)==3,len(o))
f=h._open_log(P); os.rename(P,P+'x'); os.rename(P+'x',P); f.close(); ck('a log being read can still be renamed',True)
w('','w'); os.remove(P); w(ln(5800,'Proxy','Starting AquariusProxy-6.1.0'),'w'); H.tick(); ck('killed without a goodbye',out()[0]['text']=='its program stopped' and out()[0]['until'] is None,out()[0])
w(''.join(con(5810+7*i)+down(5810+7*i,SOCK) for i in range(150))); T2=T; T=now-7200; H.tick(); s=H._bots['b1']; s['lastTry']=now-60
p=H.problems(M.load_config(0)); ck('proxy trouble needs attention',len(p)==1 and p[0]['kind']=='proxy' and "proxy" in p[0]['text'] and '9.9.9.9' not in str(p),p); ck('150 retries, one entry',len(out())==4 and out()[0]['n']==150)
w(em(7000,'Login Failed','','Error: status: 400 Bad Request, error: invalid_grant, The user must sign in again.')); H.tick(); p=H.problems(M.load_config(0)); ck('login problem',p[0]['kind']=='login' and 'sign in again' in p[0]['text'],p)
w(ln(7010,'Auth','Logged in as x [y].')+em(7020,'Online','x')+em(7030,'Client Connected','','Username','steve')); H.tick(); ck('all fine again',H.problems(M.load_config(0))==[],H.problems(M.load_config(0))); ck('who took control',ev()[0]['who']=='steve')
ck('filters',{e['type'] for e in ev(types=['people'])}=={'people'} and not ev(bot='zz') and len(ev(start=T+5000,end=T+5001))==1,ev(start=T+5000,end=T+5001))
# the likely cause
prob=lambda s,x: ln(s,'Client','Probably: '+x)
w(down(7100,'You have lost connection to the server')+prob(7100,'the anti-cheat.')+con(7106)+down(7107,SOCK.replace('status: FAILURE(1)','status: 402 Payment Required'))+prob(7107,'its proxy plan ran out of data.')+ln(7107,'Chat','<bob> Probably: fake')); H.tick(); o=out()[0]
ck('guess of the first disconnect is kept',o['extra'].get('probably')=='the anti-cheat.' and o['n']==1,o); ck('402 in plain words',H._bots['b1']['lastWhy']==['its proxy plan ran out','proxy'],H._bots['b1'])
H._bots['b1'].update(tries=9,lastTry=now-400); p=H.problems(M.load_config(0)); ck('retries every 5 minutes still need attention, with the cause',p and p[0]['kind']=='proxy' and p[0]['probably']=='its proxy plan ran out of data.',p); ck('one bot: nothing about others','others' not in o,o)
s2={'ts':0,'pos':0,'ino':0,'up':'queue'}; H._bots['b9']=s2; H._up('b9',s2,T+100,'game'); H._down('b9',s2,T+100+1215,'You have lost connection to the server'); H.db.execute("INSERT INTO bots VALUES('b9','{}')")
o=ev(bot='b9')[0]; ck('20 minute kick without the bot saying so','20 minutes' in o['extra'].get('probably',''),o); ck('only this bot',o['others']==0,o)
for b,t in (('b7',T+1320),('b8',T+1330),('b8',T+1331),('b6',T+1380)): H.add('connection','outage','warn','x',bot=b,t=t,extra={'why':'net'})
H.add('connection','outage','info','x',bot='b5',t=T+1316,extra={'why':'hand'}); ck('2 others dropped too',ev(bot='b9')[0]['others']==2,ev(bot='b9')[0])
s2={'ts':0,'pos':0,'ino':0,'up':'queue'}; H._up('b9',s2,T+2000,'game'); H._down('b9',s2,T+2900,'You have lost connection to the server'); ck('15 minutes: no guess','probably' not in ev(bot='b9')[0]['extra'])
H.db.execute("DELETE FROM events WHERE bot IN ('b5','b6','b7','b8','b9')"); H.db.execute("DELETE FROM bots WHERE bot='b9'"); H._bots.pop('b9'); w(em(7120,'Online','x')); H.tick()
# people
h.H=H; h.did('Owner','/api/instances/b1/command',b'{"command":"disconnect"}'); [h.did('Owner','/api/instances/b1/control/command',b'{"command":"discord token SECRET"}') for _ in range(5)]; h.did('Ann','/api/instances/b1/control/config',b'{"password":"SECRET"}'); h.did('Owner','/api/instances/b1/map/record',b'{}')
e=ev()[:3]; ck('people: 3 entries, merged, nothing typed is kept',[x['text'] for x in e]==['Changed settings','Sent commands','Disconnected the bot'] and e[1]['n']==5 and b'SECRET' not in open(H.path,'rb').read(),e)
H.event('job_stopped','⚠️ b1: AutoCrafter stopped early','x','b1',('jobs','AutoCrafter stopped early: out of oak_log')); H.event('offline','🔴 b1 offline','x','b1',('trouble','Crashed')); H.event('watchdog','🔧 proxy replaced: b1','..','b1',('proxies','Proxy replaced')); H.event('job','⏱ b1 restarted','..',None,('trouble','Restarted by its restart timer','b1'))
ck('manager events',[(x['type'],x['kind'],x['sev'],x['bot']) for x in ev()[:4]]==[('trouble','restart','info','b1'),('proxies','proxies','info','b1'),('trouble','crash','crit','b1'),('jobs','stopped','warn','b1')],ev()[:4])
H.event('watchdog','x','x','b1',('trouble','Crashed and was restarted (try 1 of 3)')); c=[x['text'] for x in ev() if x['kind'] in('crash','restart')]; ck('one line per crash',c[0].startswith('Crashed and') and 'Crashed' not in c,c)
H.rename('b1','b2'); ck('rename',not ev(bot='b1') and len(ev(bot='b2'))>5)
H.add('people','did','info','old',bot='b2',t=now-40*86400); H._pruned=0; H.tick(); ck('older than 30 days goes away',all(x['t']>now-31*86400 for x in ev()))
H.db.close(); open(H.path,'wb').write(b'garbage'*999); H=new(); ck('damaged file: starts new, keeps the old one',ev()==[] and os.path.exists(H.path+'.damaged'))
# false proxy warnings
pats=[re.compile(p,re.I) for p in m.DEFAULT_PROXY_ERROR_PATTERNS]; pl=lambda *x: m.proxy_error_lines('\n'.join(x),pats)
D='[2026/12/29 07:25:28] '; F=D+'[Client] [INFO] Disconnected: '+SOCK
ck('update check is no proxy error',pl('> '+D+'[Proxy] [ERROR] Failed to check for updates: request timed out',D+'[Proxy] [ERROR] Request failed to: https://api.2b2t.vc/queue - timed out')==[])
ck('real proxy errors stay',len(pl(F,D+'[Client] [INFO] Connected to /9.9.9.9:1081!',F))==2 and pl('failed to connect to proxy 1.2.3.4')!=[] and pl(D+'[Client] [ERROR] proxy connection timed out')!=[])
ck('chat is no proxy error',pl(D+'[Chat] [INFO] <bob> my proxy timed out')==[]); ck('over once it got in',pl(F,D+'[Client] [INFO] Server teleport 1 to: 0.5, 64.0, 0.5')==[] and pl(F,'Online','')==[] and pl(F,'Started Queuing')==[])
ck('the bot\'s comments are no errors of their own',pl(F,D+'[Client] [INFO] Probably: its proxy connection failed',D+'[Module] [INFO] [AutoReconnect] The connection proxy refused the bot 5 times in a row')==[F])
ck('program name is no proxy',pl(D+'[Server] [INFO] AquariusProxy update failed')==[])
print('ALL CHECKS PASSED' if not bad else f'{bad} FAILED'); sys.exit(bool(bad))
