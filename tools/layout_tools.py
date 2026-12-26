"""Stable new-project layout; legacy projects keep their original paths."""
from pathlib import Path

def configure(spec,directory,root):
    directory=Path(directory).resolve();root=Path(root).resolve()
    for name in ('成片','封面','发布文案','制作记录'):(directory/name).mkdir(exist_ok=True)
    record=directory/'制作记录';work=root/'work'/spec['episode'];work.mkdir(parents=True,exist_ok=True)
    def convert(v):
        if isinstance(v,dict):return {k:convert(x) for k,x in v.items()}
        if isinstance(v,list):return [convert(x) for x in v]
        if isinstance(v,str):
            try:
                p=Path(v)
                if p.is_absolute() and p.is_relative_to(directory):
                    if p==directory:return directory.relative_to(root).as_posix()
                    rel=p.relative_to(directory)
                    if rel.parts[0]=='样片':p=directory/'成片'/Path(*rel.parts[1:])
                    elif rel.parts[0]=='配音':p=work/rel
                    elif rel.name in ('混音.wav','混音.wav.receipt.json','混音-raw.wav','混音-raw.wav.receipt.json'):p=work/rel
                    else:p=record/rel
                    return p.relative_to(root).as_posix()
            except (OSError,ValueError):pass
        return v
    result=convert(spec)
    result.update(episode_directory=directory.relative_to(root).as_posix(),record_directory=record.relative_to(root).as_posix(),state_directory=record.relative_to(root).as_posix(),work_directory=work.relative_to(root).as_posix(),material_source=(record/'制作主数据.json').relative_to(root).as_posix(),layout_version=2)
    return result

def refresh_entry(record):
    """Render the current entry from progress while retaining the authored project notes."""
    import json
    import os
    record = Path(record)
    state = json.loads((record/'进度.json').read_text(encoding='utf-8-sig'))
    note = record/'本期说明.md'
    start, end = '<!-- 当前入口 -->', '<!-- 当前入口结束 -->'
    old = note.read_text(encoding='utf-8-sig') if note.exists() else ''
    if old.startswith(start):
        if end not in old:
            raise ValueError('本期说明当前入口不完整')
        old = old.split(end, 1)[1].lstrip('\n')
    lines = [start, '# '+record.parent.name, '',
             '任务范围　'+str(state.get('task_scope') or state.get('scope') or '见当期授权记录'),
             '', '当前阶段　'+str(state.get('current_stage') or state.get('stage') or '见进度'),
             '', '[进度与待办](进度.json)']
    if state.get('current_action'):
        lines[-1] += ' · '+str(state['current_action'])
    if state.get('current_delivery') and state.get('delivery_manifest'):
        for label, key in [('当前采用成片','current_delivery'), ('交付清单','delivery_manifest')]:
            path = Path(state[key])
            if path.is_absolute():
                relative = Path(os.path.relpath(path,record)).as_posix()
                lines[-1] += f' · [{label}](<{relative}>)'
    lines += ['', end, '']
    if old and '## 制作记录与历史版本' not in old:
        old = '## 制作记录与历史版本\n\n'+old
    body = '\n'.join(lines)+'\n'+old
    if not note.exists() or body != note.read_text(encoding='utf-8-sig'):
        temp = note.with_suffix('.md.tmp')
        temp.write_text(body,encoding='utf-8')
        temp.replace(note)

def register_episode(directory):
    """The series index is navigation only; scope and version live in the episode."""
    directory = Path(directory)
    index = directory.parent/'影片索引.md'
    target = f'{directory.name}/制作记录/本期说明.md'
    text = index.read_text(encoding='utf-8-sig') if index.exists() else '# 已制作影片\n'
    if f']({target})' not in text:
        temp = index.with_suffix('.md.tmp')
        temp.write_text(text.rstrip()+f'\n\n- [{directory.name}]({target})\n',encoding='utf-8')
        temp.replace(index)
