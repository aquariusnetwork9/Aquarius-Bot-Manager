"""Self-check for the Database page: logins, which bots can record, their settings, access. No network, no real bots.
  python test_database.py <path-to-manager.py-directory>            quick
  python test_database.py <path-to-manager.py-directory> --server   also downloads and runs a real PostgreSQL (about 1 minute)"""
import atexit,base64,hashlib,hmac,json,os,shutil,sys,tempfile,time
sys.path.insert(0,sys.argv[1]); import manager as m, bot_database as D, bot_stats as S
R=tempfile.mkdtemp(prefix='abm-db-'); atexit.register(lambda: shutil.rmtree(R,ignore_errors=True)); C=os.path.join(R,'instances.json'); bad=0
def ck(n,ok,i=''):
    global bad; bad+=not ok; print('PASS' if ok else 'FAIL',n,'' if ok else i)
def bot(n,db,addr='connect.2b2t.org',repo='AquariusProxy'):
    d=os.path.join(R,n); os.makedirs(d); json.dump({'client':{'server':{'address':addr}},'database':db,'other':1},open(os.path.join(d,'config.json'),'w')); json.dump({'repo_name':repo},open(os.path.join(d,'launch_config.json'),'w')); return {'name':n,'dir':d}
E=dict(enabled=False,host='',port=5432,username='',password=''); RL=dict(redisAddress='redis://localhost:7181',redisUsername='',redisPassword='')
there=dict(enabled=True,host='localhost',port=5432,username='w',password='secret-pw',lock=dict(RL,redisAddress='redis://127.0.0.1:6379',redisUsername='default',redisPassword='redis-pw'))
I=[bot('new',dict(E,lock=dict(RL,type='REDIS'))),bot('old',dict(E,lock=RL)),bot('zen',dict(E,lock=RL),repo='ZenithProxy'),bot('else',dict(there,lock=dict(there['lock'],type='REDIS'))),bot('else2',there),bot('away',dict(E,lock=dict(RL,type='REDIS')),addr='6b6t.org')]
json.dump({'instances':I,'settings':{}},open(C,'w')); D.M,D._CFG_PATH=m,C; m.instance_status=lambda i:'stopped'
cfg=lambda: m.load_config(C); read=lambda n: json.load(open(os.path.join(R,n,'config.json')))
def wait():
    while D.JOB and D.JOB['running']: time.sleep(.05)
    return D.JOB['error']
post=lambda what,**p: D.handle(cfg(),'/api/database/'+what,p)
for u,p in (('postgres','longenough'),('Bad','longenough'),('pg_x','longenough'),('ok','short'),('ok','has space 1'),('ok',"quote'1234"),('1x','longenough')):
    try: D._check_login(u,p); ck(f'refuses {u}/{p}',False)
    except ValueError: pass
D._check_login('aquarius','My.pass-word_1!'); v=D.scram_verifier('pw'); it,rest=v[14:].split('$')[0],v.split('$'); salt=base64.b64decode(rest[1].split(':')[1]); sp=hashlib.pbkdf2_hmac('sha256',b'pw',salt,4096)
ck('verifier',rest[0]=='SCRAM-SHA-256' and rest[2].split(':')[1]==base64.b64encode(hmac.new(sp,b'Server Key','sha256').digest()).decode(),v)
s=D.status(); f=s['found']; ck('database found in the bots',len(f)==1 and f[0]['bots']==['else','else2'] and f[0]['host']=='127.0.0.1' and f[0]['lock']=='redis',f); ck('no passwords in the answer','secret-pw' not in json.dumps(s) and 'redis-pw' not in json.dumps(s))
ck('no second database by accident','already record' in post('setup',user='a',password='longenough')[0]['error'])
own={'port':5999,'user':'aquarius','password':'My.pass-word_1!','admin_password':'x','on':False}; D._change(lambda s:s.update(use='own',own=own)); t=D.target(D._settings())
ck('stored encrypted' if m.secretstore.available() else 'stored',not m.secretstore.available() or 'My.pass-word' not in open(C).read())
r={b['name']:b for b in D.bot_rows(cfg(),t)}; ck('who can',not r['new']['why'] and 'newer' in r['old']['why'] and 'Zenith' in r['zen']['why'] and r['else']['elsewhere']=='localhost:5432' and r['away']['note'],r)
bad_=D._set_bots(cfg(),['new','old','zen','else'],t,True); ck('old ones refused',set(bad_)=={'old','zen'},bad_)
d=read('new'); ck('settings written',d['other']==1 and d['database']['enabled'] and d['database']['port']==5999 and d['database']['lock']['type']=='POSTGRES' and d['database']['lock']['redisAddress']==RL['redisAddress'],d)
ck('now recording',[b['name'] for b in D.bot_rows(cfg(),t) if b['on']]==['new','else']); D._set_bots(cfg(),['new'],t,False); ck('and off',not read('new')['database']['enabled'] and read('new')['database']['host']=='127.0.0.1')
D._change(lambda s:s.update(use='external',external=dict(D.found_in_bots(cfg(),t)[0]))); D._change(lambda s:s['external'].pop('bots')); t=D.target(D._settings()); bad_=D._set_bots(cfg(),['old','zen','new'],t,True); ck('with Redis every bot can',not bad_ and read('zen')['database']['lock']['redisPassword']=='redis-pw' and 'type' not in read('zen')['database']['lock'] and read('new')['database']['lock']['type']=='REDIS',bad_)
sent=[]; m.instance_status=lambda i:'running'; nap=time.sleep; time.sleep=lambda s:None; m.send_command=lambda i,c:(sent.append(c),c=='database off' and json.dump(dict(read(i['name']),database=dict(read(i['name'])['database'],enabled=False)),open(os.path.join(i['dir'],'config.json'),'w')))
D.set_bot(I[0],t,False); time.sleep=nap; ck('running bot: through its console',sent==['database off'],sent)
class X(m.Handler):
    def __init__(s,own): s.o=own; s.out=[]; s.headers={}
    def _json(s,d,c=200,**k): s.out.append(c)
    def _is_owner(s,p): return s.o
src=open(os.path.join(sys.argv[1],'manager.py'),encoding='utf-8').read(); ck('admins only',all('_is_owner(princ)' in src.split(x)[1][:120] for x in ('if path == "/api/database":','if path.startswith(("/api/database/", "/api/discord/")):')))
ck('word needed to delete',post('remove',confirm='yes')[1]==400)
get=lambda what,**q: S.handle(cfg(),what,{k:[str(v)] for k,v in q.items()})
ck('stats: no database in use',S.handle({'raw':{'settings':{}},'instances':[]},'overview',{})==({'off':True,'found':False},200))
def stats(db):
    """The 2b2t Stats page (bot_stats.py): first with next to nothing in the database, then with a few entries."""
    d,c=get('overview',span='all'); ck('stats: empty overview',c==200 and d['queue'] is None and d['queue_points']==[] and d['restarts']==[] and d['killers']==[],d)
    ck('stats: empty pages',get('deaths')==({'rows':[],'more':False},200) and get('online')==({'t':None,'names':[]},200) and get('player',name='nobody')==({'found':False},200))
    bob,al='2a4d9a32-7ab4-37b8-8e1e-616cd8bc44f6','11111111-7ab4-37b8-8e1e-616cd8bc44f6'
    for q,*a in (("INSERT INTO connections VALUES (now()-interval '2 hours','JOIN','Bobby',$1),(now()-interval '1 hour','LEAVE','Bobby',$1),(now()-interval '10 minutes','JOIN','bob',$1)",bob),
        ("INSERT INTO deaths (time,death_message,victim_player_name,victim_player_uuid,killer_player_name,killer_player_uuid,weapon_name) VALUES (now(),'bob killed al_ex','al_ex',$2,'bob',$1,'Sword'),(now()-interval '1 minute','al_ex fell','al_ex',$2,NULL,NULL,NULL)",bob,al),
        ("INSERT INTO playtime (player_name,player_uuid,playtime_seconds,start_time,end_time) VALUES ('bob',$1,300,now()-interval '10 minutes',now()-interval '5 minutes'),('bob',$1,300,now()-interval '5 minutes',now())",bob),
        ("INSERT INTO queuelength (time,regular,prio) SELECT now()-n*interval '1 hour',100+n,n FROM generate_series(0,5) n",),("INSERT INTO tablist (player_name,player_uuid,time) VALUES ('bob',$1,now())",bob),
        ("INSERT INTO chats SELECT now()-n*interval '1 second','100% <b>_x\\y '||n,'al_ex',$1 FROM generate_series(1,150) n",al)): db.query(q,*a)
    S._CACHE.clear(); d,_=get('overview',span='24h'); ck('stats: overview',d['queue']['regular']==100 and len(d['queue_points'])==6 and d['killers']==[{'name':'bob','n':1}] and d['playtime']==[{'name':'bob','n':600}],d)
    p,_=get('player',name='BOBBY'); ck('stats: player by an old name',p['found'] and p['name']=='Bobby' and p['online'] and p['since'] and p['visits']==2 and p['playtime']==600 and (p['kills'],p['deaths'],p['chats'])==(1,0,1) and {n['name'] for n in p['names']}=={'bob','Bobby'},p)
    a,_=get('chat',q='100% <b>_x\\y'); b,_=get('chat',q='100% <b>_x\\y',before=a['rows'][-1]['t']); ck('stats: chat search, older ones',len(a['rows'])==100 and a['more'] and len(b['rows'])==50 and not b['more'],(len(a['rows']),len(b['rows'])))
    ck('stats: % and _ are plain characters',not get('chat',q='1%0')[0]['rows'] and not get('chat',q='b>zx')[0]['rows'] and len(get('chat',q='_x\\',name='AL_EX')[0]['rows'])==100)
    ck('stats: deaths',len(get('deaths')[0]['rows'])==2 and len(get('deaths',name='bob')[0]['rows'])==1 and len(get('deaths',name='al_ex')[0]['rows'])==2)
    ck('stats: suggestions and online',get('suggest',q='BOB')[0]=={'names':['bob','Bobby']} and get('online')[0]['names']==['bob'],get('suggest',q='BOB'))
    ck('stats: bad input explained',get('player',name="x' OR 1=1")[1]==400 and get('chat',q='ab')[1]==400 and get('chat',before='x')[1]==400 and get('nothing')[1]==404)
    try:
        with S._Db(D.target(D._settings())) as c: c.query("INSERT INTO restarts VALUES (now())")
        ck('stats: read-only',False)
    except D.PgError as e: ck('stats: read-only','read-only' in str(e),e)
if '--server' in sys.argv:
    m.instance_status=lambda i:'stopped'; json.dump({'instances':[],'settings':{}},open(C,'w')); D.M,D._CFG_PATH=m,C
    try:
        D.prepare(); ck('prepared, then off',not wait() and D.has_data() and not D._server_pid(),D.JOB); post('setup',user='aquarius',password='My.pass-word_1!'); ck('switched on',not wait(),D.JOB); s=D.status(); ck('status',s.get('stats') and len(s['stats']['tables'])==11,s); o=D._settings()['own']
        db=D.Pg('127.0.0.1',o['port'],'aquarius','My.pass-word_1!'); db.query("INSERT INTO chats VALUES (now(),'é 😀','bob','2a4d9a32-7ab4-37b8-8e1e-616cd8bc44f6')"); ck('reads and writes',db.query('SELECT chat, $1::int AS n, NULL AS x FROM chats',7)==[{'chat':'é 😀','n':7,'x':None}])
        for q in ('DELETE FROM chats','UPDATE chats SET chat=1::text','DROP TABLE chats','CREATE TABLE x(a int)'):
            try: db.query(q); ck('bots may not: '+q,False)
            except D.PgError: pass
        stats(db)
        post('login',user='other',password='Another.pass_2?'); ck('new login',not wait(),D.JOB)
        try: D.Pg('127.0.0.1',o['port'],'aquarius','My.pass-word_1!'); ck('old login gone',False)
        except D.PgError as e: ck('old login gone','refused' in D.say_why(e))
        post('off'); ck('off',not wait() and not D._server_pid()); post('on'); ck('on, data kept',not wait() and D.status()['stats']['tables'][0]['rows']==151); post('remove',confirm='delete'); ck('deleted',not wait() and not D.has_data() and not D._settings().get('own'),D._settings())
    finally: D.stop_server() if D.has_data() else None
print('ALL PASS' if not bad else f'{bad} FAILED'); sys.exit(bool(bad))
