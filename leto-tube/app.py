"""Local development BFF; serves assets, provider adapters and per-browser OAuth sessions."""
import os,json,time,secrets,hashlib,base64,threading,re,mimetypes
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import urlparse,parse_qs,urlencode
import providers as p

ROOT=Path(__file__).parent/'public'
PORT=int(os.getenv('PORT','8080')); ORIGIN=os.getenv('PUBLIC_ORIGIN',f'http://localhost:{PORT}').rstrip('/')
SESSIONS={}; CACHE={}; LOCK=threading.Lock(); TTL=3600*12

def configured(source):
    return (bool(os.getenv('GOOGLE_CLIENT_ID') and os.getenv('GOOGLE_CLIENT_SECRET')) if source=='youtube' else bool(os.getenv('VK_CLIENT_ID')) if source=='vk' else False)

def token(session,source):
    t=session.get('tokens',{}).get(source,{})
    return t.get('access_token') if t.get('expires',0)>time.time()+10 else None

def cache_call(key,fn):
    with LOCK:
        entry=CACHE.get(key)
        if entry and entry[0]>time.time():return entry[1]
    result=fn()
    with LOCK:
        if len(CACHE)>250:CACHE.clear()
        CACHE[key]=(time.time()+120,result)
    return result

def result(fn):
    try:return {'state':'ok','videos':fn()}
    except p.NotConfigured as e:return {'state':'unconfigured','message':str(e),'videos':[]}
    except p.ProviderError as e:return {'state':'error','message':str(e),'videos':[]}
    except Exception:return {'state':'error','message':'Не удалось обработать ответ платформы','videos':[]}

def imported_yt(t):
    # A bounded first 50 native subscriptions; the UI labels this limit.
    rows=p.yt('subscriptions',{'part':'snippet','mine':'true','maxResults':50},t).get('items',[])
    return [dict(source='youtube',channelId=s['snippet']['resourceId']['channelId'],channel=s['snippet']['title'],channelUrl='https://www.youtube.com/channel/'+s['snippet']['resourceId']['channelId']) for s in rows if s.get('snippet',{}).get('resourceId',{}).get('channelId')]

def sync_action(session,data):
    source=data.get('source'); kind=data.get('kind'); ident=data.get('id'); enabled=data.get('enabled')
    if kind not in ('like','subscription') or type(enabled)!=bool or not p.valid_source_id(source,ident,kind=='subscription'):raise ValueError('Некорректное действие')
    t=token(session,source)
    if not t:raise p.ProviderError('Подключите аккаунт этой платформы в настройках')
    if source=='youtube':
        if kind=='like':p.yt('videos/rate',{'id':ident,'rating':'like' if enabled else 'none'},t,verb='POST')
        else:
            ch=p.yt_channel_id(ident,token=t)
            rows=p.yt('subscriptions',{'part':'id','mine':'true','forChannelId':ch},t).get('items',[])
            if enabled and not rows:p.yt('subscriptions',{'part':'snippet'},t,verb='POST',body={'snippet':{'resourceId':{'kind':'youtube#channel','channelId':ch}}})
            if not enabled:
                for x in rows:p.yt('subscriptions',{'id':x['id']},t,verb='DELETE')
    elif source=='vk':
        if kind=='like':
            owner,video=ident.split('_');p.vk('likes.add' if enabled else 'likes.delete',{'type':'video','owner_id':owner,'item_id':video},t)
        elif ident.startswith('-'):
            # Joining a VK community is the native operation for community-owned videos.
            if p.vk('groups.join' if enabled else 'groups.leave',{'group_id':ident[1:]},t)!=1:raise p.ProviderError('VK не подтвердил изменение сообщества')
        else:raise p.ProviderError('Для личного канала VK используйте кнопку на оригинальном сервисе')
    else:raise p.ProviderError('Общедоступный API записи RUTUBE не подтверждён')
    return {'ok':True,'enabled':enabled}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt,*args):
        # Never log OAuth authorization codes, tokens or search parameters.
        print(self.command,urlparse(self.path).path,flush=True)
    def session(self):
        if hasattr(self,'sess'):return self.sess
        cookie=SimpleCookie()
        try:cookie.load(self.headers.get('Cookie',''))
        except Exception:pass
        sid=cookie.get('leto_sid'); sid=sid.value if sid else ''; now=time.time()
        with LOCK:
            for k in list(SESSIONS):
                if SESSIONS[k]['last']<now-TTL:SESSIONS.pop(k,None)
            if sid not in SESSIONS:
                if len(SESSIONS)>=2000:raise ValueError('Слишком много сессий')
                sid=secrets.token_urlsafe(32);SESSIONS[sid]={'last':now,'csrf':secrets.token_urlsafe(24),'tokens':{},'oauth':{}}
                self.new_cookie=sid
            self.sess=SESSIONS[sid];self.sess['last']=now
        return self.sess
    def reply(self,status,body=None,ctype='application/json; charset=utf-8',location=None):
        if not isinstance(body,bytes):body=json.dumps(body or {},ensure_ascii=False).encode()
        self.send_response(status);self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(body)))
        self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','strict-origin-when-cross-origin');self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https:; frame-src https://www.youtube-nocookie.com https://www.youtube.com https://vk.com https://vkvideo.ru https://www.vk.com https://rutube.ru; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if hasattr(self,'new_cookie'):self.send_header('Set-Cookie','leto_sid='+self.new_cookie+'; Path=/; HttpOnly; SameSite=Lax'+('; Secure' if ORIGIN.startswith('https:') else ''))
        self.send_header('Cache-Control','no-store' if ctype.startswith('application/json') or location else 'no-cache')
        if location:self.send_header('Location',location)
        self.end_headers();self.wfile.write(body)
    def redirect(self,path):self.reply(302,b'',location=path)
    def do_GET(self):
        try:self.get()
        except (ValueError,TypeError) as e:self.reply(400,{'error':str(e)})
        except p.ProviderError as e:self.reply(502,{'error':str(e)})
        except Exception:self.reply(500,{'error':'Внутренняя ошибка сервера'})
    def get(self):
        u=urlparse(self.path); path=u.path; q={k:v[0] for k,v in parse_qs(u.query).items()}
        if path=='/api/status':
            s=self.session();self.reply(200,{'csrf':s['csrf'],'accounts':{src:{'configured':configured(src),'connected':bool(token(s,src))} for src in p.SOURCES},'routeConfigured':bool(os.getenv('YOUTUBE_METADATA_PROXY')),'routeState':s.get('routeState','not_checked')});return
        if path=='/api/catalog':
            s=self.session(); query=q.get('q','').strip()[:120];cat=q.get('category','Все');route=q.get('route')=='1'; sources=[k for k in p.SOURCES if k in q.get('sources',','.join(p.SOURCES)).split(',')]
            if cat not in p.CATEGORIES:raise ValueError('Неизвестная категория')
            def load(src):
                if src=='youtube':fn=lambda:p.yt_catalog(query,cat,route,token(s,src) if not os.getenv('YOUTUBE_API_KEY') else None)
                elif src=='vk':fn=lambda:p.vk_catalog(query,cat,token(s,src))
                else:fn=lambda:p.ru_catalog(query,cat)
                personal=bool(token(s,src)) and src!='rutube'
                value=result(fn if personal else lambda:cache_call((src,query,cat,route if src=='youtube' else False),fn))
                if src=='youtube' and route and os.getenv('YOUTUBE_METADATA_PROXY') and os.getenv('YOUTUBE_API_KEY'):s['routeState']='ok' if value['state']=='ok' else 'error'
                return src,value
            with ThreadPoolExecutor(max_workers=3) as e:values=dict(e.map(load,sources))
            self.reply(200,{'sources':values,'routeState':s.get('routeState','not_checked')});return
        if path=='/api/embed':
            ident=q.get('id');src=q.get('source')
            if src!='vk' or not p.valid_source_id(src,ident):raise ValueError('Некорректный ID')
            self.reply(200,{'embed':cache_call(('vkembed',ident),lambda:p.vk_embed(ident))});return
        if path=='/api/import':
            s=self.session();t=token(s,'youtube')
            self.reply(200,{'subscriptions':imported_yt(t) if t else [],'limit':50});return
        if path.startswith('/auth/'):
            bits=path.split('/'); src=bits[2] if len(bits)>2 else ''
            if src not in ('youtube','vk') or not configured(src):raise ValueError('OAuth не настроен')
            s=self.session(); redirect=ORIGIN+'/auth/'+src+'/callback'
            if len(bits)==3:
                state=secrets.token_urlsafe(32); verifier=secrets.token_urlsafe(64); challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
                s['oauth'][src]={'state':state,'verifier':verifier,'time':time.time()}
                params={'response_type':'code','redirect_uri':redirect,'state':state,'code_challenge':challenge,'code_challenge_method':'S256'}
                if src=='youtube':params.update(client_id=os.environ['GOOGLE_CLIENT_ID'],scope='https://www.googleapis.com/auth/youtube.force-ssl');url='https://accounts.google.com/o/oauth2/v2/auth'
                else:params.update(client_id=os.environ['VK_CLIENT_ID'],scope=os.getenv('VK_SCOPES','video,groups'));url='https://id.vk.com/authorize'
                self.redirect(url+'?'+urlencode(params));return
            if len(bits)==4 and bits[3]=='callback':
                pending=s['oauth'].pop(src,{})
                if not pending or pending['time']<time.time()-600 or not secrets.compare_digest(pending['state'],q.get('state','')) or not q.get('code'):
                    self.redirect('/?auth=error');return
                params={'grant_type':'authorization_code','code':q['code'],'redirect_uri':redirect,'code_verifier':pending['verifier']}
                try:
                    if src=='youtube':params.update(client_id=os.environ['GOOGLE_CLIENT_ID'],client_secret=os.environ['GOOGLE_CLIENT_SECRET']);url='https://oauth2.googleapis.com/token'
                    else:params.update(client_id=os.environ['VK_CLIENT_ID'],device_id=q.get('device_id',''),state=pending['state']);url='https://id.vk.com/oauth2/auth'
                    t=p.http_json(url,data=params,method='POST');s['tokens'][src]={'access_token':t['access_token'],'expires':time.time()+int(t.get('expires_in',3600))}
                except Exception:self.redirect('/?auth=error');return
                self.redirect('/?auth='+src);return
            self.reply(404,{'error':'Не найдено'});return
        if path.startswith('/api/') or path.startswith('/auth/'):self.reply(404,{'error':'Не найдено'});return
        target=(ROOT/('index.html' if path=='/' else path.lstrip('/'))).resolve()
        if not target.is_relative_to(ROOT.resolve()) or not target.is_file():self.reply(404,b'Not found','text/plain');return
        self.reply(200,target.read_bytes(),mimetypes.guess_type(target)[0] or 'application/octet-stream')
    def do_POST(self):
        try:
            s=self.session(); origin=self.headers.get('Origin')
            if origin!=ORIGIN or not secrets.compare_digest(self.headers.get('X-CSRF-Token',''),s['csrf']):self.reply(403,{'error':'Недопустимый источник запроса'});return
            n=int(self.headers.get('Content-Length','0'))
            if n<1 or n>24000:raise ValueError('Некорректный размер запроса')
            data=json.loads(self.rfile.read(n));path=urlparse(self.path).path
            if not isinstance(data,dict):raise ValueError('Ожидался JSON-объект')
            if path=='/api/action':self.reply(200,sync_action(s,data));return
            if path=='/api/logout':
                s['tokens'].pop(data.get('source'),None);self.reply(200,{'ok':True});return
            if path=='/api/latest':
                channels=data.get('channels',[]);route=data.get('route') is True
                if not isinstance(channels,list) or len(channels)>12:raise ValueError('Не более 12 каналов за запрос')
                def load(ch):
                    src=ch.get('source'); ident=ch.get('channelId'); key=f'{src}:{ident}'
                    if not p.valid_source_id(src,ident,True):return key,{'state':'error','videos':[]}
                    if src=='youtube':fn=lambda:p.yt_latest(ident,route,token(s,src) if not os.getenv('YOUTUBE_API_KEY') else None)
                    elif src=='vk':fn=lambda:p.vk_latest(ident,token(s,src))
                    else:fn=lambda:p.ru_latest(ident)
                    # Latest checks must not advance a watermark using cached data.
                    return key,result(fn)
                if not all(isinstance(x,dict) for x in channels):raise ValueError('Некорректный канал')
                with ThreadPoolExecutor(max_workers=3) as e:values=dict(e.map(load,channels))
                self.reply(200,{'channels':values});return
            self.reply(404,{'error':'Не найдено'})
        except (ValueError,TypeError) as e:self.reply(400,{'error':str(e)})
        except p.ProviderError as e:self.reply(502,{'error':str(e)})
        except Exception:self.reply(500,{'error':'Внутренняя ошибка сервера'})

if __name__=='__main__':
    print('ЛетоТюб:',ORIGIN,flush=True); ThreadingHTTPServer((os.getenv('HOST','127.0.0.1'),PORT),Handler).serve_forever()
