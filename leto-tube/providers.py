"""Adapters translate public platform metadata into one catalog schema. No media relay."""
import os,re,datetime as dt, html
from urllib.parse import urlparse
import requests

SOURCES=('youtube','vk','rutube')
CATEGORIES={'Все':'','Игры':'игры','Музыка':'музыка','Юмор':'юмор','Фильмы':'фильмы','Технологии':'технологии','Путешествия':'путешествия'}
YT_CATS={'1':'Фильмы','10':'Музыка','20':'Игры','23':'Юмор','28':'Технологии','19':'Путешествия'}
YT_IDS={v:k for k,v in YT_CATS.items()}
class ProviderError(Exception): pass
class NotConfigured(ProviderError): pass

def valid_source_id(source, ident, channel=False):
    rules={'youtube': (r'UC[\w-]{22}|@[\w.\-]{2,100}',r'[\w-]{11}'), 'vk': (r'-?\d{1,15}',r'-?\d{1,15}_\d{1,15}'), 'rutube':(r'\d{1,15}',r'[a-fA-F0-9]{32}')}
    return source in rules and isinstance(ident,str) and bool(re.fullmatch(rules[source][0 if channel else 1],ident,flags=re.ASCII))

def http_json(url, *, params=None, data=None, token=None, route=False, method='GET'):
    # Only callers below choose fixed upstream endpoints. No URL from the browser is fetched.
    headers={'Accept':'application/json','User-Agent':'LetoTube/1.0'}
    if token: headers['Authorization']='Bearer '+token
    proxy=os.environ.get('YOUTUBE_METADATA_PROXY','') if route and not token else ''
    if proxy and urlparse(url).hostname != 'www.googleapis.com': raise ProviderError('Маршрут разрешён только для метаданных YouTube')
    try:
        r=requests.request(method,url,params=params,data=data,headers=headers,timeout=(4,9),allow_redirects=False,proxies={'https':proxy} if proxy else None)
    except requests.RequestException: raise ProviderError('Источник не отвечает или недоступен') from None
    if r.status_code==204: return {}
    if not 200<=r.status_code<300: raise ProviderError(f'Источник вернул HTTP {r.status_code}')
    try: result=r.json()
    except ValueError: raise ProviderError('Источник вернул не JSON') from None
    if not isinstance(result,dict): raise ProviderError('Неожиданный формат ответа')
    if 'error' in result:
        err=result['error']; code=err.get('error_code',err.get('code','')) if isinstance(err,dict) else ''
        raise ProviderError(f'API отклонил запрос ({code})' if code else 'API отклонил запрос')
    return result

def yt(method,params,token=None,route=False,verb='GET',body=None):
    if not token:
        key=os.getenv('YOUTUBE_API_KEY')
        if not key: raise NotConfigured('Нужен YOUTUBE_API_KEY')
        params={**params,'key':key}
    if body is None:
        return http_json('https://www.googleapis.com/youtube/v3/'+method,params=params,token=token,route=route,method=verb)
    # Only used for a documented OAuth write; never uses the metadata route.
    try:
        r=requests.request(verb,'https://www.googleapis.com/youtube/v3/'+method,params=params,json=body,headers={'Authorization':'Bearer '+token},timeout=(4,9),allow_redirects=False)
    except requests.RequestException: raise ProviderError('YouTube не отвечает') from None
    if not 200<=r.status_code<300: raise ProviderError(f'YouTube вернул HTTP {r.status_code}')
    return r.json() if r.content else {}

def vk(method,params,token=None,verb='POST'):
    params={'v':'5.199',**params}
    data=http_json('https://api.vk.com/method/'+method,params=params if verb=='GET' else None,data=params if verb=='POST' else None,token=token,method=verb)
    if 'response' not in data: raise ProviderError('VK: пустой ответ API')
    return data['response']

def seconds(iso):
    m=re.fullmatch(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?',iso or '')
    return sum(int(x or 0)*y for x,y in zip(m.groups(),(3600,60,1))) if m else None

def img(s):
    return s if isinstance(s,str) and urlparse(s).scheme=='https' else ''

def thumbnail(choices):
    for key in ('maxres','standard','high','medium','default'):
        if choices.get(key,{}).get('url'): return img(choices[key]['url'])
    return ''

def yt_rows(items,route=False,token=None):
    ids=list(dict.fromkeys(x.get('snippet',{}).get('channelId') for x in items if x.get('snippet',{}).get('channelId')))
    avatars={}
    if ids:
        try: avatars={x['id']:thumbnail(x['snippet'].get('thumbnails',{})) for x in yt('channels',{'part':'snippet','id':','.join(ids)},token,route).get('items',[])}
        except ProviderError: pass
    rows=[]
    for x in items:
        s=x.get('snippet',{}); i=x.get('id'); c=s.get('channelId')
        if not valid_source_id('youtube',i) or not valid_source_id('youtube',c,True): continue
        if x.get('status',{}).get('embeddable') is False: continue
        rows.append(dict(source='youtube',id=i,title=html.unescape(s.get('title','')),channel=html.unescape(s.get('channelTitle','')),channelId=c,channelUrl='https://www.youtube.com/channel/'+c,thumbnail=thumbnail(s.get('thumbnails',{})),avatar=avatars.get(c,''),duration=seconds(x.get('contentDetails',{}).get('duration')),published=s.get('publishedAt'),views=x.get('statistics',{}).get('viewCount'),category=YT_CATS.get(s.get('categoryId'),'Другое'),url='https://www.youtube.com/watch?v='+i,embed='https://www.youtube-nocookie.com/embed/'+i,sample=False))
    return rows

def yt_details(ids,route=False,token=None):
    if not ids: return []
    return yt_rows(yt('videos',{'part':'snippet,contentDetails,statistics,status','id':','.join(ids[:50])},token,route).get('items',[]),route,token)

def yt_catalog(query,category,route=False,token=None):
    if not query:
        p={'part':'snippet,contentDetails,statistics,status','chart':'mostPopular','maxResults':18,'regionCode':'RU'}
        if category in YT_IDS: p['videoCategoryId']=YT_IDS[category]
        return yt_rows(yt('videos',p,token,route).get('items',[]),route,token)
    p={'part':'snippet','q':query,'type':'video','maxResults':18,'videoEmbeddable':'true','safeSearch':'moderate','relevanceLanguage':'ru'}
    if category in YT_IDS:p['videoCategoryId']=YT_IDS[category]
    result=yt('search',p,token,route)
    return yt_details([x['id']['videoId'] for x in result.get('items',[]) if x.get('id',{}).get('videoId')],route,token)

def yt_channel_id(ident,route=False,token=None):
    if ident.startswith('UC'):return ident
    rows=yt('channels',{'part':'id','forHandle':ident},token,route).get('items',[])
    if not rows: raise ProviderError('Канал YouTube не найден')
    return rows[0]['id']

def yt_latest(ident,route=False,token=None):
    channel=yt_channel_id(ident,route,token)
    x=yt('channels',{'part':'contentDetails','id':channel},token,route).get('items',[])
    if not x: raise ProviderError('Канал YouTube не найден')
    playlist=x[0]['contentDetails']['relatedPlaylists']['uploads']
    rows=yt('playlistItems',{'part':'contentDetails','playlistId':playlist,'maxResults':12},token,route).get('items',[])
    return yt_details([i['contentDetails']['videoId'] for i in rows],route,token)

def ru_rows(result,category='Все'):
    rows=[]
    for x in result:
        if any(x.get(k) for k in ('is_hidden','is_deleted','is_adult','is_locked','is_paid')): continue
        i=x.get('id'); a=x.get('author') or {}; c=str(a.get('id',''))
        if not valid_source_id('rutube',i) or not valid_source_id('rutube',c,True): continue
        name=(x.get('category') or {}).get('name','').lower()
        guessed=next((v for keys,v in [(['игр'],'Игры'),(['музык'],'Музыка'),(['юмор','развлечен'],'Юмор'),(['фильм','кино','мульт'],'Фильмы'),(['технолог','наук'],'Технологии'),(['путешеств','природ'],'Путешествия')] if any(k in name for k in keys)), 'Другое')
        rows.append(dict(source='rutube',id=i,title=x.get('title',''),channel=a.get('name',''),channelId=c,channelUrl='https://rutube.ru/video/person/'+c+'/',thumbnail=img(x.get('thumbnail_url')),avatar=img(a.get('avatar_url')),duration=x.get('duration'),published=x.get('publication_ts') or x.get('created_ts'),views=x.get('hits'),category=guessed if category=='Все' else category,url='https://rutube.ru/video/'+i+'/',embed='https://rutube.ru/play/embed/'+i,sample=False))
    return rows

def ru_catalog(query,category):
    q=' '.join(filter(None,[query,CATEGORIES[category]])) or 'интересное'
    return ru_rows(http_json('https://rutube.ru/api/search/video/',params={'query':q,'page':1,'limit':18}).get('results',[]),category)

def ru_latest(ident):
    return ru_rows(http_json('https://rutube.ru/api/video/person/'+ident+'/',params={'page':1,'limit':12}).get('results',[]))

def vk_rows(data,category='Все'):
    rows=[]; groups={-int(x['id']):x for x in data.get('groups',[])}; users={int(x['id']):x for x in data.get('profiles',[])}; authors={**groups,**users}
    for x in data.get('items',[]):
        owner=x.get('owner_id'); i=f'{owner}_{x.get("id")}'; c=str(owner)
        if x.get('is_private') or x.get('content_restricted') or not valid_source_id('vk',i): continue
        a=authors.get(owner,{})
        name=a.get('name') or ' '.join(filter(None,[a.get('first_name'),a.get('last_name')])) or f'Канал {owner}'
        previews=sorted(x.get('image',[]) or [],key=lambda z:z.get('width',0)); thumb=previews[-1].get('url','') if previews else ''
        player=x.get('player',''); u=urlparse(player)
        if u.scheme!='https' or u.hostname not in ('vk.com','vkvideo.ru','www.vk.com') or u.path!='/video_ext.php': player=''
        stamp=x.get('date'); date=dt.datetime.fromtimestamp(stamp,dt.timezone.utc).isoformat() if stamp else None
        rows.append(dict(source='vk',id=i,title=x.get('title',''),channel=name,channelId=c,channelUrl='https://vk.com/videos'+c,thumbnail=img(thumb),avatar=img(a.get('photo_100')),duration=x.get('duration'),published=date,views=x.get('views'),category=category if category!='Все' else 'Другое',url='https://vkvideo.ru/video'+i,embed=player,sample=False))
    return rows

def vk_catalog(query,category,token=None):
    token=token or os.getenv('VK_READ_TOKEN')
    if not token: raise NotConfigured('Нужен разрешённый VK API-токен с правом video')
    q=' '.join(filter(None,[query,CATEGORIES[category]])) or 'интересное'
    return vk_rows(vk('video.search',{'q':q,'count':18,'sort':2,'filters':'vk','adult':0,'extended':1},token),category)

def vk_latest(ident,token=None):
    token=token or os.getenv('VK_READ_TOKEN')
    if not token:raise NotConfigured('Нужен доступ VK video')
    return vk_rows(vk('video.get',{'owner_id':ident,'count':12,'extended':1},token))

def vk_embed(ident):
    data=vk('video.getOembed',{'url':'https://vkvideo.ru/video'+ident},verb='GET')
    m=re.search(r'src=[\"\']([^\"\']+)',data.get('html',''))
    url=html.unescape(m.group(1)) if m else ''; u=urlparse(url)
    if u.scheme!='https' or u.hostname not in ('vk.com','vkvideo.ru','www.vk.com') or u.path!='/video_ext.php':raise ProviderError('Встраивание этого ролика недоступно')
    return url
