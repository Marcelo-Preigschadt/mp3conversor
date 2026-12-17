"""Lista MP3 Web: single-origin UI, bounded background jobs, temporary files."""
from __future__ import annotations
import base64, copy, hmac, json, os, re, secrets, shutil, subprocess, sys, tempfile
import threading, time, uuid, zipfile
import logging
from urllib.request import Request as URLRequest, urlopen
from urllib.error import HTTPError, URLError
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

ROOT=Path(__file__).resolve().parent
HOSTS={'youtube.com','www.youtube.com','m.youtube.com','music.youtube.com','youtu.be'}
ID=re.compile(r'[A-Za-z0-9_-]{11}\Z')
TAIL=re.compile(r'\s*[\[(](?:(?:official|oficial|music|video|vídeo|audio|áudio|lyric|lyrics|clipe|videoclipe|hd|hq|uhd|4k|8k|1080p|720p|visualizer|remastered|remasterizado|\d{4} remaster(?:ed)?)\s*)+[\])]\s*$',re.I)
# Optional operational limits are disabled by default. The application does
# not impose song-count, playlist-length, audio-size or daily-download quotas.
MAX_ACTIVE=max(1,int(os.getenv('MAX_ACTIVE','4')))
TTL=max(300,int(os.getenv('JOB_TTL_SECONDS','86400')))
RESERVE_BYTES=max(64,int(os.getenv('DISK_RESERVE_MB','512')))*1024**2
PROCESS_TIMEOUT=max(0,int(os.getenv('PROCESS_TIMEOUT_SECONDS','0')))
_TEMP=tempfile.TemporaryDirectory(prefix='mp3conversor-')
WORK_DIR=Path(_TEMP.name)
LOCK=threading.RLock()
JOBS={}
POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix='mp3')
STOP_CLEANER=threading.Event()
LAST_ACTIVITY=time.monotonic()
STOP_REQUESTED=False
NEXT_SHUTDOWN_ATTEMPT=0.0
LOG=logging.getLogger('uvicorn.error')
SESSION_COOKIE='mp3_session'
LAUNCH_TTL=180
SESSION_TTL=8*3600
USED_GRANTS={}

def codespace_name():
    name=os.getenv('CODESPACE_NAME','')
    return name if os.getenv('CODESPACES')=='true' and re.fullmatch(r'[a-zA-Z0-9-]{1,100}',name) else ''

def codespace_url():
    name=codespace_name()
    domain=os.getenv('GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN','app.github.dev')
    # Our public launcher accepts only the standard GitHub Codespaces domain.
    return f'https://{name}-8000.app.github.dev/' if name and domain=='app.github.dev' else ''

def launch_secret():
    # The existing scoped Codespaces secret never leaves the server.
    return os.getenv('CODESPACE_SHUTDOWN_TOKEN','').strip() if codespace_name() else ''

def signed_proof(purpose, expiration, nonce):
    secret=launch_secret()
    if not secret:return ''
    message=f'mp3-{purpose}-v1\n{codespace_name()}\n{expiration}\n{nonce}'
    return hmac.digest(secret.encode(),message.encode(),'sha256').hex()

def validate_proof(value, purpose, max_ttl):
    if not launch_secret() or not isinstance(value,str):return None
    match=re.fullmatch(r'v1\.([0-9]{10})\.([a-f0-9]{32})\.([a-f0-9]{64})',value)
    if not match:return None
    expiration,nonce,signature=match.groups()
    now=int(time.time())
    if not now<int(expiration)<=now+max_ttl:return None
    if not hmac.compare_digest(signature,signed_proof(purpose,expiration,nonce)):return None
    return int(expiration),nonce

def consume_launch(value):
    grant=validate_proof(value,'launch',LAUNCH_TTL)
    if not grant:return False
    expiration,nonce=grant
    with LOCK:
        now=int(time.time())
        for old,expiry in list(USED_GRANTS.items()):
            if expiry<=now:USED_GRANTS.pop(old,None)
        if nonce in USED_GRANTS or len(USED_GRANTS)>=4096:return False
        USED_GRANTS[nonce]=expiration
    return True

def issue_session():
    expiration=str(int(time.time())+SESSION_TTL)
    nonce=secrets.token_hex(16)
    return f'v1.{expiration}.{nonce}.{signed_proof("session",expiration,nonce)}'

def idle_minutes():
    try:return max(5,int(os.getenv('CODESPACE_IDLE_MINUTES','10')))
    except ValueError:return 10

def touch_activity():
    global LAST_ACTIVITY
    with LOCK:LAST_ACTIVITY=time.monotonic()

def stop_idle_codespace():
    """Optional real Codespaces shutdown, using a narrowly scoped server secret.
    Never uses the default repository token. Never attempts to stop a non-Codespace.
    Native GitHub idle is the fallback when this token is not configured.
    """
    global STOP_REQUESTED,NEXT_SHUTDOWN_ATTEMPT
    name=codespace_name()
    token=os.getenv('CODESPACE_SHUTDOWN_TOKEN','').strip()
    if not name or not token:return False
    with LOCK:
        now=time.monotonic()
        if STOP_REQUESTED or now<NEXT_SHUTDOWN_ATTEMPT or now-LAST_ACTIVITY<idle_minutes()*60:return False
        if any(j['status'] in ('queued','running') or j.get('readers',0) for j in JOBS.values()):return False
        req=URLRequest('https://api.github.com/user/codespaces/'+name+'/stop',method='POST',
                       headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json',
                                'X-GitHub-Api-Version':'2026-03-10','Content-Type':'application/json'},data=b'{}')
        try:
            with urlopen(req,timeout=8) as response:
                if response.status not in (200,202,204):raise RuntimeError('Unexpected status')
            STOP_REQUESTED=True
            LOG.info('Codespace stop requested after application inactivity.')
            return True
        except (HTTPError,URLError,TimeoutError,RuntimeError) as exc:
            NEXT_SHUTDOWN_ATTEMPT=time.monotonic()+300
            LOG.warning('Automatic Codespaces shutdown was not authorized or was unavailable; native timeout remains the fallback.')
            return False

def cleaner():
    while not STOP_CLEANER.wait(15):
        with LOCK:prune()
        stop_idle_codespace()

@asynccontextmanager
async def lifespan(app):
    STOP_CLEANER.clear()
    thread=threading.Thread(target=cleaner,daemon=True)
    thread.start()
    try:yield
    finally:
        STOP_CLEANER.set()
        with LOCK:
            for job in JOBS.values():job['cancel'].set()
        POOL.shutdown(wait=True,cancel_futures=True)
        thread.join(timeout=2)
        _TEMP.cleanup()

app=FastAPI(title='MP3Conversor', docs_url=None, redoc_url=None, openapi_url=None,lifespan=lifespan)

class LaunchInput(BaseModel):
    grant:str=Field(min_length=1,max_length=160)

class ScanInput(BaseModel):
    urls:list[str]=Field(min_length=1)
    limit:int=Field(default=0,ge=0)

class DownloadInput(BaseModel):
    scan_id:str
    tracks:list[str]=Field(min_length=1)
    bitrate:int=Field(default=192)

class JobStopped(Exception): pass

def normalize(raw):
    try: u=urlsplit(raw.strip())
    except ValueError: raise ValueError('Link inválido.')
    if u.scheme not in ('http','https') or u.hostname not in HOSTS or u.username or u.password:
        raise ValueError('Informe somente um link do YouTube ou YouTube Music.')
    q=parse_qs(u.query); ls=q.get('list',[''])[0]; vid=q.get('v',[''])[0] if u.path=='/watch' else u.path.rstrip('/').rsplit('/',1)[-1]
    if ls:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',ls): raise ValueError('Lista inválida.')
        if ls.startswith('RD'):
            if not ID.fullmatch(vid): vid=ls[2:]
            if not ID.fullmatch(vid): raise ValueError('Abra uma faixa do Mix e copie o link completo.')
            return f'https://www.youtube.com/watch?v={vid}&list={ls}&start_radio=1'
        return 'https://www.youtube.com/playlist?list='+ls
    if ID.fullmatch(vid): return 'https://www.youtube.com/watch?v='+vid
    raise ValueError('Link de vídeo inválido.')

def music(raw,channel=''):
    raw=str(raw or '').strip()
    while TAIL.search(raw): raw=TAIL.sub('',raw).strip()
    parts=re.split(r'\s+[-–—]\s+',raw,maxsplit=1)
    return tuple(parts) if len(parts)==2 else (re.sub(r'(?i)(?:\s+-\s+Topic|VEVO)$','',str(channel or '')).strip(),raw)

def safe_name(s,n=100):
    s=re.sub(r'[<>:"/\\|?*\x00-\x1f]','-',str(s)).strip(' .')[:n].rstrip(' .')
    if re.match(r'(?i)^(con|prn|aux|nul|com\d|lpt\d)(\.|$)',s): s='_'+s
    return s or 'Sem título'

def tracks(data,source):
    entries=data.get('entries') if isinstance(data,dict) else None
    is_list=isinstance(entries,list)
    if not is_list: entries=[data]
    album=str(data.get('title') or 'Playlist') if is_list else 'Avulsas'
    out=[]
    for i,item in enumerate(entries,1):
        if not isinstance(item,dict): continue
        vid=str(item.get('id') or '')
        if not ID.fullmatch(vid) or item.get('availability') in ('private','needs_auth','premium_only','subscriber_only'):continue
        raw=str(item.get('track') or item.get('title') or vid)
        if raw.casefold() in ('private video','[private video]','deleted video','[deleted video]'):continue
        artist,title=music(raw,item.get('artist') or item.get('uploader') or item.get('channel'))
        if item.get('track') and item.get('artist'):
            artist=str(item['artist']);title=str(item['track'])
        seconds=item.get('duration')
        if not isinstance(seconds,(int,float)):seconds=None
        if item.get('is_live'):continue
        out.append({'key':uuid.uuid4().hex,'video_id':vid,'title':title,'artist':artist,'playlist':album,
                    'index':i,'duration':seconds,'source':source})
    return out

def bin_path():
    for engine in ('node','deno'):
        p=shutil.which(engine)
        if p:return engine+':'+p
    raise RuntimeError('Motor JavaScript indisponível.')

def command():
    return [sys.executable,'-m','yt_dlp','--ignore-config','--no-colors','--encoding','utf-8',
            '--socket-timeout','15','--retries','1','--extractor-retries','1','--js-runtimes',bin_path()]

def friendly(raw):
    x=raw.casefold()
    if any(k in x for k in ('not a bot','429','http error 403','sign in to confirm','request blocked','forbidden')):
        return 'O YouTube restringiu o acesso deste servidor. Tente novamente mais tarde ou consulte conteúdo permitido.'
    if 'unviewable' in x:return 'O YouTube não disponibilizou este Mix. Tente abrir uma faixa e usar o endereço completo.'
    if 'timed out' in x or 'timeout' in x:return 'O servidor de origem demorou demais para responder.'
    return raw.strip().splitlines()[-1][:240] if raw.strip() else 'Falha no processamento.'

def run(command,job,seconds=None,cwd=None):
    if job['cancel'].is_set():raise JobStopped
    p=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf8',errors='replace',cwd=cwd,start_new_session=(os.name=='posix'))
    seconds=PROCESS_TIMEOUT if seconds is None else seconds
    deadline=time.monotonic()+seconds if seconds else None
    try:
        while True:
            if job['cancel'].is_set():raise JobStopped
            if deadline is not None and time.monotonic()>deadline:raise RuntimeError('Timeout na etapa de processamento.')
            try:
                output,_=p.communicate(timeout=0.4)
                break
            except subprocess.TimeoutExpired:continue
        if p.returncode:raise RuntimeError(friendly(output))
        return output
    finally:
        if p.poll() is None:
            try:
                if os.name=='posix':
                    import signal
                    os.killpg(p.pid,signal.SIGKILL)
                else:
                    subprocess.run(['taskkill','/PID',str(p.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
                    if p.poll() is None:p.kill()
            except ProcessLookupError:pass
            p.communicate()

def update(job,**kwargs):
    with LOCK:job.update(kwargs,updated=time.time())

def prune():
    now=time.time()
    expired=[k for k,j in JOBS.items() if j['status'] in ('done','partial','failed','cancelled') and not j.get('readers',0) and now-j['updated']>TTL]
    for k in expired:
        j=JOBS.pop(k);shutil.rmtree(j['dir'],ignore_errors=True)

def disk_available(required=0):
    return shutil.disk_usage(WORK_DIR).free >= RESERVE_BYTES+required

def start_job(kind,total,func,*args):
    with LOCK:
        prune()
        if STOP_REQUESTED:raise HTTPException(503,'Servidor em processo de desligamento.')
        active=sum(j['status'] in ('queued','running') for j in JOBS.values())
        if active>=MAX_ACTIVE:raise HTTPException(429,'Fila cheia. Aguarde as tarefas atuais.')
        if not disk_available():raise HTTPException(503,'Pouco espaço livre no servidor. Aguarde a limpeza automática.')
        key=uuid.uuid4().hex;folder=WORK_DIR/key;folder.mkdir()
        j={'id':key,'kind':kind,'status':'queued','message':'Aguardando execução…','total':total,'processed':0,
           'tracks':[],'results':[],'errors':[],'files':{},'dir':folder,'cancel':threading.Event(),'updated':time.time(),'readers':0}
        JOBS[key]=j
    def task():
        try:
            if j['cancel'].is_set():raise JobStopped
            update(j,status='running')
            func(j,*args)
            if j['cancel'].is_set():raise JobStopped
            if j['errors']:
                result='partial' if j['tracks'] or j['results'] else 'failed'
            else:result='done'
            update(j,status=result,message='Concluído' if result=='done' else 'Concluído com avisos' if result=='partial' else 'Falha na tarefa')
        except JobStopped:update(j,status='cancelled',message='Tarefa interrompida')
        except Exception as e:
            with LOCK:j['errors'].append(friendly(str(e)))
            update(j,status='failed',message='Falha na tarefa')
    POOL.submit(task)
    return key

def scan_task(j,urls,limit):
    seen=set()
    for i,url in enumerate(urls,1):
        if j['cancel'].is_set():raise JobStopped
        update(j,message=f'Consultando lista {i}/{len(urls)}')
        try:
            args=command()+['--yes-playlist','--flat-playlist','--dump-single-json','--skip-download']
            if limit:args+=['--playlist-end',str(limit)]
            output=run(args+[url],j)
            data=next((json.loads(line) for line in reversed(output.splitlines()) if line.startswith('{')),None)
            if not data:raise RuntimeError('Nenhuma informação disponível.')
            rows=tracks(data,url)
            if not rows:raise RuntimeError('Nenhuma faixa disponível nesta lista.')
            with LOCK:
                for row in rows:
                    key=(row['video_id'],row['playlist'],row['index'])
                    if key not in seen:
                        seen.add(key);j['tracks'].append(row)
        except JobStopped:raise
        except Exception as e:
            with LOCK:j['errors'].append(friendly(str(e)))
        update(j,processed=i)
    if not j['tracks'] and not j['errors']:raise RuntimeError('Nenhuma faixa disponível.')

def selected_tracks(scan,keys):
    by_key={t['key']:t for t in scan['tracks']}
    if any(k not in by_key for k in keys):raise HTTPException(400,'A seleção contém faixa desconhecida.')
    # Preserve the selected playlist order and avoid repeated downloads of the same ID.
    wanted=set(keys);seen=set();result=[]
    for t in scan['tracks']:
        if t['key'] in wanted and t['video_id'] not in seen:
            result.append(dict(t));seen.add(t['video_id'])
    return result

def download_task(j,rows,bitrate):
    cache=j['dir']/'originais';cache.mkdir()
    try:
        for i,t in enumerate(rows,1):
            if j['cancel'].is_set():raise JobStopped
            update(j,message=f'{i}/{len(rows)} • {t["title"]}')
            dest=None
            try:
                if not disk_available():raise RuntimeError('Espaço livre insuficiente no servidor.')
                url='https://www.youtube.com/watch?v='+t['video_id']
                output=run(command()+['--no-playlist','--no-progress','--no-simulate','--windows-filenames',
                          '--match-filter','!is_live','-f','bestaudio/best','-P',str(cache),'-o','%(id)s.%(ext)s',
                          '--print','after_move:FILE %(filepath)j',url],j)
                line=next((x[5:] for x in reversed(output.splitlines()) if x.startswith('FILE ')),None)
                if not line:raise RuntimeError('Áudio indisponível.')
                src=Path(json.loads(line)).resolve()
                if not src.is_file() or not src.is_relative_to(cache.resolve()):raise RuntimeError('Arquivo de origem inválido.')
                title=t['title'];artist=t['artist'];filename=safe_name(' - '.join(v for v in (artist,title) if v),140)+'.mp3'
                file_id=uuid.uuid4().hex;dest=j['dir']/(file_id+'.mp3')
                if not disk_available(src.stat().st_size):raise RuntimeError('Espaço livre insuficiente para converter.')
                run(['ffmpeg','-nostdin','-v','error','-y','-i',str(src),'-map','0:a:0','-vn','-c:a','libmp3lame','-b:a',str(bitrate)+'k',
                     '-metadata','title='+title,'-metadata','artist='+artist,str(dest)],j)
                size=dest.stat().st_size
                with LOCK:
                    j['files'][file_id]={'path':dest,'name':filename}
                    j['results'].append({'key':t['key'],'title':title,'artist':artist,'file_id':file_id,'name':filename,'size':size})
                dest=None
            except JobStopped:raise
            except Exception as e:
                with LOCK:j['errors'].append(t['title']+': '+friendly(str(e)))
            finally:
                if dest:dest.unlink(missing_ok=True)
                for path in cache.iterdir():
                    if path.is_file():path.unlink(missing_ok=True)
            update(j,processed=i)
    finally:
        shutil.rmtree(cache,ignore_errors=True)
    if j['results']:
        archive=j['dir']/'lista.zip';used=set()
        try:
            if not disk_available(sum(r['size'] for r in j['results'])):
                raise RuntimeError('Espaço insuficiente para criar o ZIP. Os MP3 individuais estão disponíveis.')
            update(j,message='Preparando arquivo ZIP…')
            with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
                for item in j['results']:
                    if j['cancel'].is_set():raise JobStopped
                    f=j['files'][item['file_id']];base=Path(f['name']).stem;n=1;name=base+'.mp3'
                    while name.casefold() in used:
                        n+=1;name=f'{base} ({n}).mp3'
                    used.add(name.casefold());z.write(f['path'],name)
            with LOCK:j['files']['zip']={'path':archive,'name':'MP3Conversor.zip'}
        except JobStopped:
            archive.unlink(missing_ok=True);raise
        except Exception as e:
            archive.unlink(missing_ok=True)
            with LOCK:j['errors'].append(friendly(str(e)))

def public_job(j):
    with LOCK:
        out=copy.deepcopy({k:j[k] for k in ('id','kind','status','message','total','processed','tracks','results','errors')})
        out['zip_ready']='zip' in j['files']
        return out

def get_job(key):
    with LOCK:
        prune()
        if key not in JOBS:raise HTTPException(404,'Tarefa expirada ou inexistente.')
        JOBS[key]['updated']=time.time()
        return JOBS[key]

def protected_headers(response):
    response.headers['Cache-Control']='no-store'
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='no-referrer'
    return response

@app.middleware('http')
async def auth(request:Request,call_next):
    path=request.url.path
    if path=='/healthz':return await call_next(request)
    if request.method not in ('GET','HEAD','OPTIONS') and request.headers.get('sec-fetch-site')=='cross-site':
        return protected_headers(JSONResponse({'detail':'Origem não autorizada.'},403))
    if path=='/api/session' and request.method=='POST':
        return protected_headers(await call_next(request))
    password=os.getenv('APP_PASSWORD','')
    if validate_proof(request.cookies.get(SESSION_COOKIE,''),'session',SESSION_TTL):
        authorized=True
    elif password:
        expected='Basic '+base64.b64encode(('lista:'+password).encode()).decode()
        authorized=hmac.compare_digest(request.headers.get('authorization','').encode(),expected.encode())
    else:
        authorized=os.getenv('LOCAL_DEV')=='1'
    if not authorized:
        # In Codespaces a short-lived signed launch grant from the controller
        # replaces the browser Basic prompt; other URLs remain protected.
        if launch_secret():
            if path=='/' and request.method=='GET':
                return protected_headers(FileResponse(ROOT/'static'/'signin.html'))
            return protected_headers(JSONResponse({'detail':'Abra o conversor pelo painel.'},401))
        if not password:
            return protected_headers(JSONResponse({'detail':'Configure APP_PASSWORD no ambiente do servidor.'},503))
        return protected_headers(JSONResponse({'detail':'Acesso restrito.'},401,headers={'WWW-Authenticate':'Basic realm="Lista MP3"'}))
    touch_activity()
    return protected_headers(await call_next(request))

@app.post('/api/session')
def launch_session(body:LaunchInput,request:Request):
    if not launch_secret():raise HTTPException(404,'Acesso pelo painel indisponível.')
    origin=request.headers.get('origin')
    if origin and origin.rstrip('/')!=codespace_url().rstrip('/'):
        raise HTTPException(403,'Origem não autorizada.')
    if not consume_launch(body.grant):
        raise HTTPException(401,'Autorização expirada ou inválida. Reabra o conversor pelo painel.')
    touch_activity()
    response=JSONResponse({'ok':True})
    response.set_cookie(SESSION_COOKIE,issue_session(),max_age=SESSION_TTL,
                        secure=True,httponly=True,samesite='strict',path='/')
    return response

@app.get('/healthz')
def health():
    ready=bool(shutil.which('ffmpeg') and (shutil.which('node') or shutil.which('deno')))
    try:import yt_dlp
    except ImportError:ready=False
    return JSONResponse({'status':'ok' if ready else 'missing-dependencies'},200 if ready else 503)

@app.get('/')
def index():return FileResponse(ROOT/'static'/'index.html')

@app.get('/api/config')
def config():return {'ttl_minutes':TTL//60,'unlimited_tracks':True,'max_active':MAX_ACTIVE,
                     'codespace_url':codespace_url(),'auto_stop':bool(codespace_name() and os.getenv('CODESPACE_SHUTDOWN_TOKEN','')),
                     'idle_minutes':idle_minutes()}

@app.post('/api/scans',status_code=202)
def scan(body:ScanInput):
    try:urls=list(dict.fromkeys(normalize(u) for u in body.urls))
    except ValueError as e:raise HTTPException(400,str(e))
    return {'job_id':start_job('scan',len(urls),scan_task,urls,body.limit)}

@app.post('/api/downloads',status_code=202)
def download(body:DownloadInput):
    if body.bitrate not in (128,192,256,320):raise HTTPException(400,'Qualidade inválida.')
    job=get_job(body.scan_id)
    if job['kind']!='scan' or job['status'] not in ('done','partial'):raise HTTPException(409,'Carregue a lista antes de baixar.')
    rows=selected_tracks(job,body.tracks)
    if not rows:raise HTTPException(400,'Nenhuma faixa selecionada.')
    return {'job_id':start_job('download',len(rows),download_task,rows,body.bitrate)}

@app.get('/api/jobs/{key}')
def status(key:str):
    with LOCK:return public_job(get_job(key))

@app.post('/api/jobs/{key}/cancel')
def cancel(key:str):
    j=get_job(key)
    if j['status'] in ('queued','running'):j['cancel'].set()
    return {'ok':True}

@app.get('/api/jobs/{key}/files/{file_id}')
def get_file(key:str,file_id:str):
    j=get_job(key)
    with LOCK:
        f=j['files'].get(file_id)
        if not f or not f['path'].is_file():raise HTTPException(404,'Arquivo indisponível.')
        j['readers']+=1
    def release():
        with LOCK:
            j['readers']-=1
            j['updated']=time.time()
        touch_activity()
    return FileResponse(f['path'],media_type='application/zip' if file_id=='zip' else 'audio/mpeg',filename=f['name'],background=BackgroundTask(release))
