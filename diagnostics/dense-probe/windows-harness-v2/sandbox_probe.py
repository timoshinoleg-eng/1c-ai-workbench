#!/usr/bin/env python3
"""Exact public corpus generator and MCP query checks extracted from the 26 Dec v2 acceptance harness; no Windows execution code."""
import hashlib, json, os, re, uuid
from pathlib import Path
SEED="wb-acceptance-public-v1-20261226"
SIZES=(1000,10000,50000)
PROFILE_BYTES={"small":4096, "heavy":131072}

class Blocked(Exception): pass

def require(condition, message):
    if not condition: raise Blocked(message)

def sha(data): return hashlib.sha256(data).hexdigest()

def digest(path):
    h=hashlib.sha256()
    with path.open("rb") as r:
        for b in iter(lambda:r.read(1024*1024),b""): h.update(b)
    return h.hexdigest()

def dump(path,data):
    with path.open("x",encoding="utf-8",newline="\n") as f:
        json.dump(data,f,ensure_ascii=False,indent=2,sort_keys=True); f.write("\n")

def hash_field(value,length=64):
    require(isinstance(value,str) and re.fullmatch(r"[0-9a-f]{"+str(length)+r"}",value), "invalid independently supplied hash")
    return value

def checked_local(path):
    require(path.is_file() and not path.is_symlink(),f"missing/nonregular file: {path.name}")
    # st_file_attributes is Windows-specific; 0x400 = FILE_ATTRIBUTE_REPARSE_POINT.
    require(not (getattr(path.stat(follow_symlinks=False),"st_file_attributes",0)&0x400),f"reparse point: {path.name}")
    return path

def match_file(path,expected):
    require(digest(checked_local(path))==hash_field(expected),f"SHA256 mismatch: {path.name}")

def module_name(i):return f"BenchModule{i:05d}"

def symbol(i,changed=False):return ("WBChanged" if changed else "WBProbe")+f"{i:05d}"

def module_path(i):return f"CommonModules/{module_name(i)}/Ext/Module.bsl"

def module_xml_path(i):return f"CommonModules/{module_name(i)}.xml"

def deterministic_uuid(name):return str(uuid.uuid5(uuid.NAMESPACE_URL,SEED+"/"+name))

def bsl(i,profile,changed=False):
    s=symbol(i,changed)
    nonce=int(sha((SEED+str(i)).encode())[:8],16)%101+1
    prefix=(f"// original public synthetic benchmark\nФункция {s}(Цена) Экспорт\n    Остаток = {nonce};\n").encode()
    # Real statements, not inert comment padding. One unique function per file.
    stmt=("    Остаток = Остаток + Цена * "+str(nonce)+";\n").encode()
    suffix=("    Возврат Остаток;\nКонецФункции\n").encode()
    return prefix+stmt*max(1,(PROFILE_BYTES[profile]-len(prefix)-len(suffix))//len(stmt))+suffix

def xml(name,kind,inner=""):
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject><{kind} uuid="{deterministic_uuid(name)}"><Properties><Name>{name}</Name>{inner}</Properties></{kind}></MetaDataObject>\n').encode()

def rows(n,profile,variant="initial"):
    require(n in SIZES and profile in PROFILE_BYTES and variant in ("initial","changed"),"unsupported corpus")
    m=n//2-1
    count=m-1 if variant=="changed" else m
    cfg=(f'<?xml version="1.0" encoding="UTF-8"?>\n<MetaDataObject><Configuration uuid="{deterministic_uuid("SyntheticBenchmark")}"><Properties><Name>SyntheticBenchmark</Name></Properties><ChildObjects>\n'
         +"".join(f"<CommonModule>{module_name(i)}</CommonModule>\n" for i in range(1,count+1))
         +"<Constant>BenchMetadataOnly</Constant>\n</ChildObjects></Configuration></MetaDataObject>\n").encode()
    yield "Configuration.xml",cfg
    yield "Constants/BenchMetadataOnly.xml",xml("BenchMetadataOnly","Constant")
    for i in range(1,count+1):
        yield module_xml_path(i),xml(module_name(i),"CommonModule","<Server>true</Server>")
        yield module_path(i),bsl(i,profile,variant=="changed" and i==1)

def expected_manifest(n,profile,variant="initial"):
    files=[{"path":p,"size":len(b),"sha256":sha(b)} for p,b in rows(n,profile,variant)]
    files.sort(key=lambda x:x["path"])
    return dict(seed=SEED,file_count=len(files),bytes=sum(x["size"] for x in files),manifest_sha256=sha(json.dumps(files,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()),files=files)

def create_fixture(root,n,profile,expected):
    root.mkdir(parents=True,exist_ok=False)
    for p,b in rows(n,profile):
        dst=root/p; dst.parent.mkdir(parents=True,exist_ok=True); dst.write_bytes(b)
    verify_fixture(root,expected)

def verify_fixture(root,expected,allow_index_db=False):
    paths={}
    for d,dirs,files in os.walk(root,followlinks=False):
        for name in dirs+files:
            p=Path(d)/name
            require(not p.is_symlink() and not (getattr(p.stat(follow_symlinks=False),"st_file_attributes",0)&0x400),"linked fixture path")
        if Path(d)==root and allow_index_db and ".code-index" in dirs: dirs.remove(".code-index")
        for name in files:
            p=Path(d)/name; paths[p.relative_to(root).as_posix()]=p
    require(set(paths)=={x["path"] for x in expected["files"]},"fixture path set differs")
    for x in expected["files"]:
        p=paths[x["path"]]
        require(p.stat().st_size==x["size"] and digest(p)==x["sha256"],"fixture content changed: "+x["path"])

def expected_small(manifest):
    return {k:v for k,v in manifest.items() if k!="files"}

def tool_result(msg):
    require(isinstance(msg,dict) and "error" not in msg and isinstance(msg.get("result"),dict),"JSON RPC error")
    r=msg["result"]
    require(r.get("isError") is not True,"MCP tool error")
    v=r.get("structuredContent")
    if v is None:
        c=r.get("content")
        require(isinstance(c,list) and len(c)==1 and c[0].get("type")=="text","unsupported MCP result")
        v=json.loads(c[0]["text"])
    require(isinstance(v,dict) and "error" not in v,"tool payload error")
    v=v.get("result",v)
    require(isinstance(v,(dict,list)) and not (isinstance(v,dict) and "error" in v),"tool payload result error")
    return v

def query_checks(call,n,profile,variant,record):
    m=n//2-1
    last=m if variant=="initial" else m-1
    def symbol_matches(i,changed=False):
        sym=symbol(i,changed);p=module_path(i);r=call("find_symbol",{"name":sym})
        fs=r["functions"]
        require(len(fs)==1 and fs[0]["name"]==sym and fs[0]["file_path"].replace("\\","/")==p and fs[0]["line_start"]==2,"symbol mismatch "+sym)
        record("exact_symbol",sym)
    for i in sorted({1,(last+1)//2,last}):
        changed=variant=="changed" and i==1
        symbol_matches(i,changed)
        name="CommonModule."+module_name(i)
        r=call("get_object_profile",{"full_name":name})
        require(r.get("found") is True and r.get("full_name")==name,"profile mismatch "+name)
        # Only the profile's exact module location is part of this synthetic
        # gate, not its structure, graph completeness or proven edge owner.
        # #70 can explicitly report complete:false for ownerless data_links.
        modules=r.get("modules")
        expected=module_path(i)
        require(isinstance(modules,list) and len(modules)==1
                and isinstance(modules[0],dict)
                and isinstance(modules[0].get("code_path"),str)
                and modules[0]["code_path"].replace(chr(92),"/")==expected
                and modules[0].get("extension_name")=="","profile module path/base marker not unique and exact "+name)
        data_links=r.get("data_links")
        if not isinstance(data_links,dict): data_links={}
        record("profile_module",{"full_name":name,"code_path":expected,"extension_name":"",
                "profile_complete":r.get("complete"),"profile_warnings":r.get("warnings"),
                "data_links_complete":data_links.get("complete"),"data_links_warnings":data_links.get("warnings"),
                "scope":"location_marker_only"})
        line=bsl(i,profile,changed).decode().splitlines()[1]
        r=call("read_file",{"path":module_path(i),"line_start":2,"line_end":2})
        require(r.get("content","").strip()==line and r.get("lines_returned")==1 and r.get("truncated") is False,"indexed source line mismatch "+module_name(i))
        record("source_line",module_name(i))
    r=call("search_function",{"query":symbol(last),"path_glob":module_path(last),"limit":5})
    # #70's FTS payload can be an array; validated by tool_result below via alternate normalization.
    hits=r if isinstance(r,list) else r["rows"] if "rows" in r else r.get("functions")
    require(isinstance(hits,list) and any(isinstance(x,dict) and x.get("name")==symbol(last) and x.get("file_path","").replace("\\","/")==module_path(last) for x in hits),"FTS last symbol missing")
    record("fts_last",symbol(last))
    r=call("bsl_sql",{"sql":"SELECT count(DISTINCT fl.path) AS matched FROM functions f JOIN files fl ON fl.id=f.file_id WHERE f.name LIKE 'WBProbe%' OR f.name LIKE 'WBChanged%'"})
    require(r.get("columns")==["matched"] and r.get("rows")==[[last]] and r.get("row_count")==1 and r.get("truncated") is False,"full indexed module count mismatch")
    record("complete_count",last)
    r=call("bsl_sql",{"sql":"SELECT count(DISTINCT full_name) AS matched FROM metadata_objects WHERE full_name LIKE 'CommonModule.BenchModule%'"})
    require(r.get("columns")==["matched"] and r.get("rows")==[[last]] and r.get("row_count")==1 and r.get("truncated") is False,"complete XML metadata count mismatch")
    record("complete_metadata_count",last)
    if variant=="changed":
        r=call("get_object_profile",{"full_name":"CommonModule."+module_name(m)})
        require(r.get("found") is False,"stale metadata after restart")
        for s in (symbol(1),symbol(m)):
            r=call("find_symbol",{"name":s})
            require(r.get("functions")==[],"stale symbol after restart: "+s)
        record("old_and_deleted_symbols_absent", True)
