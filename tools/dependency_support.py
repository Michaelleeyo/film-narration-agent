"""Conservative file references for cleanup and explicit same-content relocation."""
import copy
from pathlib import Path
from production_tools import load, save, file_digest


def protected_references(episode, root):
    root, episode = Path(root).resolve(), Path(episode).resolve()
    protected, seen = set(), set()
    def visit(value):
        if isinstance(value, dict):
            cleanup_plan='workspace' in value and ('delete' in value or 'candidates' in value)
            for key, item in value.items():
                if key in ('work_directory','workspace'):continue
                if cleanup_plan and key in ('delete','candidates'):continue
                visit(item)
        elif isinstance(value, list):
            for item in value: visit(item)
        elif isinstance(value, str) and value and not value.startswith(('http:', 'https:')):
            try: path = (root / value).resolve()
            except (OSError, ValueError): return
            if not path.exists() or path in seen: return
            seen.add(path); protected.add(path)
            if path.is_file() and path.suffix.lower() == '.json': visit(load(path))
    for path in (episode / '制作记录').rglob('*.json'): visit(str(path))
    for path in episode.glob('*.json'): visit(str(path))
    workspace = root / 'work' / episode.name.split('-')[0]
    for base in (episode, workspace):
        for path in base.rglob('*.commit.json'): visit(str(path))
    return protected


def relocate_source(spec, previous, adopted, root, folder):
    """Copy active inputs; retain original records and invalidate old receipts normally."""
    root, folder = Path(root).resolve(), Path(folder).resolve()
    old, new = (root / previous).resolve() if previous else None, Path(adopted).resolve()
    if file_digest(new) != spec['source_sha256']: raise ValueError('片源身份不一致')
    changed = {}
    def replace(value):
        if isinstance(value, dict): return {k: replace(v) for k,v in value.items()}
        if isinstance(value, list): return [replace(v) for v in value]
        if isinstance(value, str) and value:
            try:
                if (root / value).resolve() == old: return str(new)
            except (OSError, ValueError): pass
        return value
    result = replace(copy.deepcopy(spec))
    # Only active production inputs, never rewrite historical review evidence.
    locations = [(result, 'edl')]
    for key, child in [('sound_policy','plan'), ('original_sound_policy','events')]:
        if isinstance(result.get(key),dict): locations.append((result[key],child))
    for parent,key in locations:
        if not parent.get(key): continue
        path = root / parent[key]
        data = load(path); updated = replace(data)
        if data != updated:
            import hashlib, json
            stamp=hashlib.sha256(json.dumps(updated,sort_keys=True).encode()).hexdigest()[:16]
            target=folder/'恢复输入'/f'{path.stem}-{stamp}.json'
            if target.exists() and load(target)!=updated: raise ValueError('恢复输入冲突')
            save(target,updated);parent[key]=str(target);changed[str(path)]=str(target)
    result['source']=str(new)
    save(folder/'片源恢复.json',dict(previous=str(old),adopted=str(new),sha256=spec['source_sha256'],inputs=changed,
         basis='采用片源SHA一致；另存活动输入，历史证据保留，下游按新输入重新核验'))
    save(folder/'流水线-片源恢复.json',result)
    spec.clear();spec.update(result)
    return changed
