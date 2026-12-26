#!/usr/bin/env python3
"""Independent Linux-only dense fixture probe. No Windows, installation, or production claim."""
import argparse, json, os, queue, resource, shutil, subprocess as sp, tempfile, threading, time
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent/'windows-harness-v2'))
import sandbox_probe as h

CAP=3*1024**3
GIB=1024**3
PINS={
 10000: (656384731,"0fb070af9f89eea3848784c413f7ee10699f4f86a9e5f0720895027b9cfd40e2"),
 50000: (3282446257,"c5ab1a71d1e2549e271b7ae193325f0e7f02a78e82a648a59bad2c4c3ff0d3f6")
}
def read_text(path):
    try:return Path(path).read_text(errors='replace')
    except OSError:return None

def file_allocated(root):
    total=0
    if not root.exists():return 0
    for d,dirs,files in os.walk(root):
        for name in files:
            try:total+=(Path(d)/name).stat().st_blocks*512
            except FileNotFoundError:pass
    return total

def memory_events():
    # cgroup v2 current process, falling back to root cgroup if needed.
    groups=read_text('/proc/self/cgroup') or ''
    rel=next((line.split(':',2)[2].lstrip('/') for line in groups.splitlines() if line.startswith('0::')), '')
    path=Path('/sys/fs/cgroup')/rel
    return {k:read_text(path/k) for k in ('memory.events','memory.events.local','memory.current','memory.max','memory.peak')}

def process_sample():
    kids=(read_text(f'/proc/self/task/{os.getpid()}/children') or '').split()
    return {pid:[line for line in (read_text(f'/proc/{pid}/status') or '').splitlines()
        if line.startswith(('Name:','VmRSS:','VmSize:','VmHWM:','Threads:'))] for pid in kids}

def index_sample(root,home):
    items={}
    for base in (root/'.code-index',home):
        if not base.exists():continue
        for d,_,files in os.walk(base):
            for name in files:
                try:
                    p=Path(d)/name
                    if p.suffix in ('.db','.sqlite','.sqlite3') or name.endswith(('-wal','-shm')):
                        items[str(p.relative_to(base))]=p.stat().st_size
                except FileNotFoundError:pass
    return items

def monitor(work,root,home,stop,peak):
    while not stop.is_set():
        try:
            free=shutil.disk_usage(work).free
            v=os.statvfs(work)
            used=file_allocated(root/'.code-index')+file_allocated(home)
            peak[0]=max(peak[0],used)
            print('sample',json.dumps({'epoch':time.time(),'free_bytes':free,'free_inodes':v.f_favail,
                'index_home_alloc_bytes':used,'index_home_peak_bytes':peak[0],'db_wal_bytes':index_sample(root,home),'owned_children':process_sample(),
                'memory':memory_events(),'mem_available':next((x for x in (read_text('/proc/meminfo') or '').splitlines() if x.startswith('MemAvailable:')),None)}),flush=True)
        except OSError as e:
            print('sample_error',str(e),flush=True)
        stop.wait(2)


def limit():
    resource.setrlimit(resource.RLIMIT_AS,(CAP,CAP))

def reap(p,deadline):
    while True:
        pid,status,rusage=os.wait4(p.pid,os.WNOHANG)
        if pid:
            p.returncode=os.waitstatus_to_exitcode(status)
            return p.returncode,rusage.ru_maxrss
        if time.monotonic()>=deadline:
            p.kill()
            _,status,rusage=os.wait4(p.pid,0)
            p.returncode=os.waitstatus_to_exitcode(status)
            raise RuntimeError(f"owned process timed out: exit={p.returncode} RSS_KiB={rusage.ru_maxrss}")
        time.sleep(.05)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--binary',type=Path,required=True)
    parser.add_argument('--sha256',required=True)
    parser.add_argument('--n',type=int,choices=(1000,10000,50000),required=True)
    parser.add_argument('--profile',choices=('small','heavy'),default='heavy')
    parser.add_argument('--timeout',type=int,default=1800)
    parser.add_argument('--work-dir',type=Path,required=True)
    parser.add_argument('--peak-file',type=Path,required=True)
    parser.add_argument('--prior-peak-file',type=Path)
    a=parser.parse_args()
    h.require(sys.platform=='linux' and a.binary.open('rb').read(4)==b'\x7fELF','Linux ELF only')
    h.match_file(a.binary,a.sha256)
    print('binary',str(a.binary),a.sha256,'per-process_rlimit_as',CAP,'Rayon=4 Tokio=2 disk',flush=True)
    a.work_dir=a.work_dir.resolve()
    fs=sp.check_output(['findmnt','-no','FSTYPE','--target',str(a.work_dir)],text=True).strip()
    h.require(fs in ('ext4','xfs','btrfs'),'not a validated disk-backed fs: '+fs)
    free=shutil.disk_usage(a.work_dir).free
    v=os.statvfs(a.work_dir)
    source_bytes=PINS.get(a.n,(131072*a.n,))[0]
    budget=2*GIB+int(source_bytes*1.10)
    if a.n==50000:
        h.require(a.prior_peak_file is not None,'50k requires passing 10k peak receipt')
        p=json.loads(a.prior_peak_file.read_text())
        h.require(p['n']==10000 and p['profile']=='heavy' and p['status']=='PASS' and p['binary_sha256']==a.sha256 and p['manifest_sha256']==PINS[10000][1] and p['peak_bytes']>0,'invalid prior receipt')
        budget+=int(p['peak_bytes']*5*1.35)
    else:budget+=2*GIB
    print('disk_preflight',json.dumps(dict(fs=fs,free_bytes=free,required_bytes=budget,free_inodes=v.f_favail,required_inodes=a.n*3+10000)),flush=True)
    h.require(free>=budget and v.f_favail>=a.n*3+10000,'BLOCKED_CAPACITY before fixture generation')
    with tempfile.TemporaryDirectory(prefix='wb-dense-',dir=a.work_dir) as td:
        work=Path(td);root=work/'fixture';home=work/'home';home.mkdir()
        env={**os.environ,'CODE_INDEX_HOME':str(home),'RAYON_NUM_THREADS':'4','TOKIO_WORKER_THREADS':'2','MALLOC_ARENA_MAX':'2'}
        t0=time.monotonic()
        manifest=h.expected_manifest(a.n,a.profile)
        if a.profile=='heavy' and a.n in PINS:
            h.require((manifest['bytes'],manifest['manifest_sha256'])==PINS[a.n],'fixture pin mismatch')
        h.create_fixture(root,a.n,a.profile,manifest)
        print('fixture',json.dumps(h.expected_small(manifest)), 'generation_verify_s',round(time.monotonic()-t0,3),flush=True)
        stop=threading.Event(); peak=[0]
        mt=threading.Thread(target=monitor,args=(work,root,home,stop,peak),daemon=True)
        mt.start()
        try:
            # Every sample remains in the workflow log, including nonzero exits.
            t0=time.monotonic()
            deadline=t0+a.timeout
            for args in (['init','--path',str(root)],['index',str(root),'--force']):
                if args[0]=='index':(root/'.code-index/config.json').write_text('{"storage_mode":"disk","chunk_budget_bytes":33554432}')
                start=time.monotonic()
                logfile=work/(args[0]+'.log')
                with logfile.open('wb') as out:
                    p=sp.Popen([str(a.binary),*args],env=env,stdout=out,stderr=sp.STDOUT,preexec_fn=limit)
                    rc,rss=reap(p,deadline)
                print(args[0],'exit',rc,'rss_kib_wait4',rss,'elapsed_s',round(time.monotonic()-start,3),flush=True)
                print(logfile.read_text(errors='replace'),flush=True)
                h.require(rc==0,f'{args[0]} failed')
            dblog=work/'serve.log'
            with dblog.open('wb') as err:
                p=sp.Popen([str(a.binary),'serve','--path','onec='+str(root),'--transport','stdio'],env=env,stdin=sp.PIPE,stdout=sp.PIPE,stderr=err,preexec_fn=limit)
                q=queue.Queue()
                def reader():
                    while True:
                        row=p.stdout.readline(2*1024*1024)
                        q.put(row)
                        if not row:break
                threading.Thread(target=reader,daemon=True).start()
                n=0
                def rpc(method,params,notify=False):
                    nonlocal n
                    n+=1
                    msg={'jsonrpc':'2.0','method':method,'params':params}
                    if not notify:msg['id']=n
                    p.stdin.write(json.dumps(msg,ensure_ascii=False).encode()+b'\n');p.stdin.flush()
                    if notify:return
                    end=min(deadline,time.monotonic()+120)
                    while time.monotonic()<end:
                        line=q.get(timeout=max(.01,end-time.monotonic()))
                        h.require(line and line.endswith(b'\n'),'stdio EOF/oversize')
                        response=json.loads(line)
                        if response.get('id')==n:return response
                    raise RuntimeError('RPC timed out')
                try:
                    rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'dense-linux-probe','version':'1'}})
                    rpc('notifications/initialized',{},True)
                    def call(name,args):
                        return h.tool_result(rpc('tools/call',{'name':name,'arguments':{'repo':'onec',**args}}))
                    def record(key,value):
                        print('PASS',key,json.dumps(value,ensure_ascii=False),'elapsed_to_query_s',round(time.monotonic()-t0,3),flush=True)
                    h.query_checks(call,a.n,a.profile,'initial',record)
                finally:
                    p.stdin.close()
                    rc,rss=reap(p,min(deadline,time.monotonic()+20))
                    print('serve exit',rc,'rss_kib_wait4',rss,flush=True)
                    h.require(rc==0,'serve close failed')
        finally:
            stop.set();mt.join(timeout=5)
            print('memory_final',json.dumps(memory_events()),flush=True)
        peak[0]=max(peak[0],file_allocated(root/'.code-index')+file_allocated(home))
        h.verify_fixture(root,manifest,True)
        h.dump(a.peak_file,dict(n=a.n,profile=a.profile,status='PASS',binary_sha256=a.sha256,manifest_sha256=manifest['manifest_sha256'],peak_bytes=peak[0]))
        h.match_file(a.binary,a.sha256)
        print('PASS_SYNTHETIC_LINUX_DENSE; per-process virtual address limit only; aggregate Windows Job/RAM/install/live 1C NOT_RUN',flush=True)
    h.match_file(a.binary,a.sha256)
if __name__=='__main__':main()
