from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
import json, secrets, random, threading, os, time, hmac, hashlib, base64
from urllib.request import Request, urlopen
from urllib.parse import quote

ROOMS = {}; LOCK = threading.RLock(); SUITS='SHDC'
RANKS='23456789TJQKA'; ROOT=Path(__file__).resolve().parent

def deal(r):
    d=[s+x for s in SUITS for x in RANKS]; random.SystemRandom().shuffle(d)
    r['round_id']=r.get('round_id',0)+1
    r.update(hands=[sorted(d[i*13:i*13+13]) for i in range(4)], phase='trump', trump=None, turn=r['dealer'], table=[], tricks=[0,0], last=[], winner=None, message='Выберите козырь', next_at=0)

def finish(r):
    winner=next(i for i,n in enumerate(r['tricks']) if n>=7)
    r['score'][winner]+=1; r['winner']=winner; r['match_over']=r['score'][winner]>=7; r['phase']='end'; r['message']=f'Команда {winner+1} выиграла раздачу'; r['dealer']=(r['dealer']+1)%4

def allowed(r,p):
    h=r['hands'][p]
    if not r['table']: return h
    suit=r['table'][0]['card'][0]; return [c for c in h if c[0]==suit] or h

def play(r,p,c):
    if r['phase']!='play' or p!=r['turn'] or c not in allowed(r,p): raise ValueError('Недопустимый ход')
    r['hands'][p].remove(c); r['table'].append({'p':p,'card':c})
    if len(r['table'])<4: r['turn']=(p+1)%4; return
    lead=r['table'][0]['card'][0]
    def key(e):
        s,x=e['card']; return (2 if s==r['trump'] else 1 if s==lead else 0,RANKS.index(x))
    w=max(r['table'],key=key)['p']; r['tricks'][w%2]+=1; r['last']=r['table'][:]; r['turn']=w; r['phase']='collect'; r['next_at']=time.monotonic()+1.6; r['message']=r['players'][w]['name']+' забирает взятку'

def advance(r):
    if r['phase']=='collect' and time.monotonic()>=r['next_at']:
        if max(r['tricks'])>=7: finish(r)
        else: r['table']=[]; r['phase']='play'; r['message']=''

def view(r,p):
    advance(r)
    return dict(round_id=r.get('round_id',0), match_over=r.get('match_over',False), code=r['code'], you=p, players=[x['name'] for x in r['players']], phase=r['phase'], dealer=r['dealer'], turn=r.get('turn'), trump=r.get('trump'), hand=r.get('hands',[[],[],[],[]])[p], counts=[len(h) for h in r.get('hands',[[],[],[],[]])], table=r.get('table',[]), tricks=r.get('tricks',[0,0]), score=r['score'], winner=r.get('winner'), message=r.get('message',''), legal=allowed(r,p) if r['phase']=='play' and r['turn']==p else [])

def action(a):
    op=a.get('op'); name=str(a.get('name','')).strip()[:24]
    if op in ('create','join'):
        password=os.environ.get('FRIENDS_PASS','')
        if password and not secrets.compare_digest(str(a.get('password','')).encode(),password.encode()): raise ValueError('Неверный пароль компании')
        for k,v in list(ROOMS.items()):
            if time.time()-v.get('seen',0)>86400: del ROOMS[k]
        if op=='create' and len(ROOMS)>=500: raise ValueError('Сервер занят')
        if not name: raise ValueError('Введите имя')
        if op=='create':
            code=secrets.token_hex(3).upper()
            while code in ROOMS: code=secrets.token_hex(3).upper()
            r={'code':code,'players':[],'phase':'lobby','dealer':0,'score':[0,0],'seen':time.time(),'signals':[[],[],[],[]]}; ROOMS[code]=r
        else:
            code=str(a.get('code','')).strip().upper(); r=ROOMS.get(code)
            if not r: raise ValueError('Комната не найдена')
        if r['phase']!='lobby' or len(r['players'])>=4: raise ValueError('Комната заполнена')
        token=secrets.token_urlsafe(24); r['seen']=time.time(); r['players'].append({'name':name,'token':token,'voice':None,'voice_seen':0}); p=len(r['players'])-1
        return {'token':token,'state':view(r,p)}
    r=ROOMS.get(str(a.get('code','')).upper()); token=a.get('token')
    if not r: raise ValueError('Комната закрыта. Создайте новую.')
    p=next((i for i,x in enumerate(r['players']) if x['token']==token),None)
    if p is None: raise ValueError('Недействительный вход')
    r['seen']=time.time()
    advance(r)
    if op=='voice':
        me=r['players'][p]; vid=a.get('vid')
        if not isinstance(vid,str) or not 8<=len(vid)<=80: raise ValueError('Неверный голосовой сеанс')
        if a.get('off'):
            if me['voice']==vid: me.update(voice=None,voice_seen=0); r['signals'][p].clear()
            return {'ok':True}
        if me['voice']!=vid: me['voice']=vid; r['signals'][p].clear()
        me['voice_seen']=time.time()
        peers=[x['voice'] if time.time()-x['voice_seen']<12 else None for x in r['players']]
        msgs=r['signals'][p][:]; r['signals'][p].clear()
        return {'peers':peers,'signals':msgs,'ice':ice_config(me)}
    elif op=='signal':
        target=a.get('to'); me=r['players'][p]; msg=a.get('msg')
        if type(target)!=int or not 0<=target<len(r['players']) or target==p or not isinstance(msg,dict): raise ValueError('Неверный сигнал')
        other=r['players'][target]
        if me['voice']!=a.get('vid') or not me['voice'] or other['voice']!=a.get('target_vid') or not other['voice']: raise ValueError('Голосовой сеанс изменился')
        if len(r['signals'][target])<200: r['signals'][target].append({'from':p,'vid':me['voice'],'target_vid':other['voice'],'msg':msg})
        return {'ok':True}
    elif op=='start':
        if p!=0 or r['phase']!='lobby' or len(r['players'])!=4: raise ValueError('Нужны четыре игрока и организатор')
        deal(r)
    elif op=='trump':
        s=a.get('suit')
        if r['phase']!='trump' or p!=r['dealer'] or not isinstance(s,str) or len(s)!=1 or s not in SUITS: raise ValueError('Сейчас нельзя выбрать козырь')
        r.update(trump=s,phase='play',turn=p,message='')
    elif op=='play': play(r,p,a.get('card'))
    elif op=='next':
        if p!=0 or r['phase']!='end': raise ValueError('Следующую раздачу запускает организатор')
        if r.get('match_over'): r['score']=[0,0]; r['match_over']=False
        deal(r)
    elif op!='state': raise ValueError('Неизвестная команда')
    return {'state':view(r,p)}

def ice_config(player):
    key=os.environ.get('TURN_KEY_ID','')
    secret=os.environ.get('TURN_KEY_API_TOKEN','')
    if key and secret and os.environ.get('FRIENDS_PASS'):
        now=time.time()
        if player.get('ice_until',0)>now: return player['ice_cache']
        if player.get('ice_retry',0)<now:
            player['ice_retry']=now+60
            try:
                req=Request('https://rtc.live.cloudflare.com/v1/turn/keys/'+quote(key,safe='')+'/credentials/generate-ice-servers',data=b'{"ttl":43200}',headers={'Authorization':'Bearer '+secret,'Content-Type':'application/json'},method='POST')
                with urlopen(req,timeout=4) as response: ice=json.load(response)['iceServers']
                if not isinstance(ice,list) or not ice: raise ValueError('Invalid ICE response')
                player.update(ice_until=now+39600,ice_cache=ice)
                return ice
            except Exception:
                print('TURN unavailable; using STUN fallback',flush=True)
    servers=[]
    urls=os.environ.get('STUN_URLS','stun:stun.cloudflare.com:3478').split(',')
    if any(urls): servers.append({'urls':[x for x in urls if x]})
    turn=os.environ.get('TURN_URLS',''); secret=os.environ.get('TURN_SECRET','')
    if turn and secret:
        user=str(int(time.time())+86400)+':kort'
        credential=base64.b64encode(hmac.new(secret.encode(),user.encode(),hashlib.sha1).digest()).decode()
        servers.append({'urls':turn.split(','),'username':user,'credential':credential})
    return servers

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path=='/health':
            self.send_response(200); self.send_header('Content-Length','2'); self.end_headers(); self.wfile.write(b'OK'); return
        if self.path.split('?')[0]!='/': self.send_error(404); return
        b=(ROOT/'index.html').read_bytes(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        if self.path!='/api': self.send_error(404); return
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=65536: raise ValueError('Неверный запрос')
            a=json.loads(self.rfile.read(n))
            with LOCK: data=action(a)
            status=200
        except (ValueError,TypeError,KeyError,AttributeError) as e: data={'error':str(e)}; status=400
        b=json.dumps(data,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self,*args): pass

if __name__=='__main__':
    port=int(os.environ.get('PORT','8080')); print(f'KORT Friends: http://localhost:{port}',flush=True); ThreadingHTTPServer(('0.0.0.0',port),Handler).serve_forever()
