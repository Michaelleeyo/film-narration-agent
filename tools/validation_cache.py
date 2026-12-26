"""Content-bound check receipts. A missing/changed dependency or receipt is a cache miss."""
import hashlib, inspect, json
from pathlib import Path
from copy import deepcopy

def records(spec,root):return root/spec.get('record_directory',spec['episode_directory'])

def identity(value,root):
    files={};seen=set()
    def visit(v):
        if isinstance(v,dict):
            for x in v.values():visit(x)
        elif isinstance(v,list):
            for x in v:visit(x)
        elif isinstance(v,str) and v and not v.startswith(('http:','https:')):
            try:
                p=(root/v).resolve()
                if not p.is_file() or str(p) in seen:return
                seen.add(str(p));st=p.stat()
                # Large media retain the existing size/mtime identity convention.
                sha=hashlib.sha256(p.read_bytes()).hexdigest() if st.st_size<25_000_000 else None
                files[str(p)]=[st.st_size,sha if sha else st.st_mtime_ns]
                if p.suffix=='.json':visit(json.loads(p.read_text(encoding='utf-8-sig')))
            except (OSError,ValueError):return
    visit(value)
    return dict(config=value,files=files)

def checked(kind,spec,root,values,implementations,run):
    root=Path(root);folder=records(spec,root)/'检查缓存';folder.mkdir(parents=True,exist_ok=True)
    from qc_gate import atomic,config,stamp
    cfg=config();versions=cfg.get('check_versions',{})
    key=identity(values,root)
    selected=cfg.get('cache_rules',{}).get(kind,[])
    implementation_hashes=[]
    for implementation in implementations:
        if isinstance(implementation,Path):
            data=implementation.read_bytes()
            name=str(implementation.resolve())
        else:
            name=f'{getattr(implementation, "__module__", type(implementation).__module__)}.{getattr(implementation, "__qualname__", type(implementation).__qualname__)}'
            try:
                data=inspect.getsource(implementation).encode('utf-8')
            except (OSError,TypeError):
                try:
                    source=inspect.getsourcefile(implementation)
                except TypeError:
                    source=None
                if source:
                    data=Path(source).read_bytes()
                else:
                    # Non-function callables, such as a runtime substitute,
                    # must not share a receipt across distinct instances.
                    data=repr(implementation).encode('utf-8')
        implementation_hashes.append((name,hashlib.sha256(data).hexdigest()))
    key['implementation']=stamp([kind,versions.get(kind,1),{k:cfg['rules'][k] for k in selected},implementation_hashes])
    stamp=hashlib.sha256(json.dumps(key,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    path=folder/f'{kind}-{stamp}.json'
    if path.is_file():
        try:
            receipt=json.loads(path.read_text(encoding='utf-8'))
            result=receipt['result'];sha=hashlib.sha256(json.dumps(result,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            if receipt['identity']==key and receipt['result_sha256']==sha and not result.get('issues') and result.get('result') in ('pass','pending_review'):
                return deepcopy(result)
        except (OSError,ValueError,KeyError,TypeError):pass
    result=run()
    if not result.get('issues') and result.get('result') in ('pass','pending_review'):
        receipt=dict(identity=key,result=result,result_sha256=hashlib.sha256(json.dumps(result,sort_keys=True,ensure_ascii=False).encode()).hexdigest())
        atomic(path,json.dumps(receipt,ensure_ascii=False,indent=2))
    return result


def prune_cache(cache_dir, keep=2, dry_run=False):
    """淘汰检查缓存中的过期历史世代：磁盘仍存在的音频/片段凭据全部保留，其余按类别保留最新 keep 份。"""
    cache_dir = Path(cache_dir)
    if not cache_dir.is_dir():
        return {'kept': 0, 'removed': 0, 'freed_bytes': 0}
    groups = {}
    kept = 0
    for path in cache_dir.glob('*.json'):
        stem = path.stem
        kind = stem.rsplit('-', 1)[0] if '-' in stem else stem
        try:
            st = path.stat()
            data = json.loads(path.read_text(encoding='utf-8'))
            cfg = data.get('identity', {}).get('config', {})
        except (OSError, ValueError, AttributeError):
            cfg = {}
            st = path.stat()
        if kind in ('wav', 'signal') and isinstance(cfg, dict):
            target = cfg.get('file')
            if target and Path(target).is_file():
                kept += 1
                continue
            unit_prefix = Path(target).name.split('-', 1)[0] if target else ''
            group_key = (kind, unit_prefix)
        else:
            group_key = (kind, '')
        groups.setdefault(group_key, []).append((st.st_mtime_ns, st.st_size, path))
    removed = 0
    freed = 0
    for group_key, items in groups.items():
        items.sort(key=lambda r: r[0], reverse=True)
        limit = 1 if group_key[0] in ('wav', 'signal') else max(1, int(keep))
        kept += min(len(items), limit)
        for _, sz, path in items[limit:]:
            if not dry_run:
                path.unlink(missing_ok=True)
            removed += 1
            freed += sz
    return {'kept': kept, 'removed': removed, 'freed_bytes': freed}


def main(argv=None):
    import argparse
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description='淘汰各期制作记录/检查缓存中的过期旧世代 JSON')
    parser.add_argument('--keep', type=int, default=2, help='每类全集缓存保留最新份数（默认 2）')
    parser.add_argument('--dry-run', action='store_true', help='仅统计不删除')
    args = parser.parse_args(argv)
    total_kept = total_removed = total_freed = 0
    for cdir in sorted((root / '影片制作').glob('EP*/制作记录/检查缓存')):
        res = prune_cache(cdir, keep=args.keep, dry_run=args.dry_run)
        total_kept += res['kept']
        total_removed += res['removed']
        total_freed += res['freed_bytes']
        if res['removed']:
            print(f"{cdir.parents[1].name}: 保留 {res['kept']}，清理 {res['removed']}（{res['freed_bytes'] // 1024} KB）")
    mode = '预计可清理' if args.dry_run else '已清理'
    print(f"合计：保留 {total_kept}，{mode} {total_removed} 个过期缓存文件（{total_freed // 1024} KB）")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
