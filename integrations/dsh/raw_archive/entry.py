"""Manual W11 desktop entry. Does not scan a profile or initialize a service."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from raw_archive import snapshot
else:
    from . import snapshot

VERSION = '1.0.0'


def runtime_paths():
    # Set only by the local installer. Do not consult a snapshot, the current
    # directory or PATH for an executable. Saving and restoring do not need it.
    path = Path(__file__).resolve().parent.parent / 'desktop-runtime.json'
    if not path.is_file():
        return None
    cfg = json.loads(path.read_bytes())
    return cfg['node'], cfg['asar']


def smoke():
    with tempfile.TemporaryDirectory(prefix='w11-') as td:
        root = Path(td)
        data = {'turns': [{'id': '1', 'role': 'user', 'text': '  展柜编号 QL-803。\r\n'},
                          {'id': '2', 'role': 'assistant', 'text': ''},
                          {'id': '3', 'role': 'user', 'text': '末轮未回答。'}]}
        source = root / 'conversation.json'
        source.write_bytes(json.dumps(data, ensure_ascii=False).encode('utf8'))
        saved = root / 'demo.w11.db'
        expected = snapshot.save(source, saved)
        if snapshot.verify(saved) != expected:
            raise RuntimeError('invalid manifest')
        hit = snapshot.lookup(saved, 'QL803', features=True)
        if not hit or hit[0]['text'] != data['turns'][0]['text']:
            raise RuntimeError('lookup mismatch')
        snapshot.restore(saved, root / 'restored')
        if (root / 'restored' / source.name).read_bytes() != source.read_bytes():
            raise RuntimeError('restore mismatch')
    return '通过：原始字节、空白和末轮保留，型号原位定位、恢复校验一致。'


def window(*, probe=False):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter.scrolledtext import ScrolledText

    root = tk.Tk()
    if probe:
        root.withdraw()
    root.title('记忆原文库 · W11')
    root.geometry('790x570')
    root.minsize(650, 490)
    pane = ttk.Frame(root, padding=(22, 18))
    pane.pack(fill='both', expand=True)
    pane.columnconfigure(0, weight=1)
    pane.rowconfigure(6, weight=1)
    ttk.Label(pane, text='记忆原文库', font=('Microsoft YaHei UI', 18, 'bold')).grid(row=0, sticky='w')
    ttk.Label(pane, text='W11   ·   本地离线   ·   只在你选择文件后操作').grid(row=1, sticky='w', pady=(3, 12))
    bar = ttk.Frame(pane)
    bar.grid(row=2, sticky='ew')
    selected = tk.StringVar(value='尚未选择备份')
    ttk.Label(pane, textvariable=selected, wraplength=600).grid(row=3, sticky='w', pady=12)
    archive = None
    searchbar = ttk.Frame(pane)
    searchbar.grid(row=4, sticky='ew', pady=(0, 8))
    searchbar.columnconfigure(0, weight=1)
    entry = ttk.Entry(searchbar)
    entry.grid(row=0, column=0, sticky='ew', ipady=4)
    features = tk.BooleanVar(value=False)
    ttk.Checkbutton(searchbar, text='编号 / 时间反查', variable=features).grid(row=0, column=1, padx=10)
    ttk.Label(pane, text='原文定位 · 仅当前可见文本，最多 3 条 / 360 字').grid(row=5, sticky='w')
    output = ScrolledText(pane, wrap='word', font=('Microsoft YaHei UI', 10), height=10, padx=12, pady=10)
    output.grid(row=6, sticky='nsew', pady=(6, 12))
    ttk.Label(pane, text='单日志快照，不含外置附件和工作区登记。恢复只写新目录，不挂载到桌面。',
              wraplength=610).grid(row=7, sticky='w')

    def show(text):
        output.configure(state='normal')
        output.delete('1.0', 'end')
        output.insert('1.0', text)
        output.configure(state='disabled')

    def guard(action):
        def call(*_):
            root.configure(cursor='watch')
            root.update_idletasks()
            try:
                action()
            except FileExistsError:
                show('目标已存在，未覆盖。请选择一个新名称。')
            except snapshot.NotProjectable:
                show('当前日志与本机只读解码器不兼容或日志不完整。已保留原始字节，不用旧消息代替当前视图。')
            except Exception:
                show('本次操作未通过校验。请检查文件类型、权限、是否已停止写入以及目标是否可用。\n'
                     '未完成的输出不能作为有效备份，请保留原件。')
            finally:
                root.configure(cursor='')
        return call

    def choose(db, info):
        nonlocal archive
        archive = Path(db)
        selected.set('当前备份：' + archive.name)
        entry.delete(0, 'end')
        show('原件字节校验通过\n\n文件：{}\n长度：{:,} 字节\nSHA-256：{}\n\n'
             '这里只核对保存的字节，不代表其他附件、分支或历史事件完整。'.format(
                 info['path'], info['size'], info['sha256']))

    def save():
        p = filedialog.askopenfilename(title='选择一份已停止写入的日志',
                                       filetypes=[('DSH V4 日志', snapshot.LOG), ('合成样例', 'conversation.json')])
        if not p:
            return
        if not messagebox.askokcancel('确认离线备份', '只备份这一份日志，可能包含敏感信息。备份库未加密。\n'
                                      '请确认已停止写入、有权备份，保存到私有目录，不要放在共享盘或 .dsh。'):
            return
        dest = filedialog.asksaveasfilename(title='保存到新的私有文件', defaultextension='.w11.db',
                                            initialfile='会话快照.w11.db', filetypes=[('原文库', '*.w11.db')])
        if dest:
            choose(dest, snapshot.save(p, dest))

    def open_saved():
        p = filedialog.askopenfilename(title='选择自己保存的可信备份', filetypes=[('原文库', '*.w11.db')])
        if p:
            choose(p, snapshot.verify(p))

    def export():
        if archive is None:
            return show('请先打开或创建备份。')
        parent = filedialog.askdirectory(title='选择私有父目录，下面将新建 restored-w11 文件夹', mustexist=True)
        if parent:
            target = Path(parent) / 'restored-w11'
            if messagebox.askokcancel('恢复副本', '恢复原始文件到新目录，不会覆盖或写入桌面会话。\n' + str(target)):
                snapshot.restore(archive, target)
                show('恢复完成，原始文件哈希一致。\n\n' + str(target))

    def search():
        if archive is None:
            return show('请先打开或创建备份。')
        if not entry.get().strip():
            return show('请输入要定位的原文、编号或时间。')
        hits = snapshot.lookup(archive, entry.get(), runtime=runtime_paths(), features=features.get())
        show('\n\n'.join('【{}】\n{}'.format(m['role'], m['text']) for m in hits) or
             '没有符合候选与字数限制的原文。不能据此断言历史中不存在。')

    def self_check():
        show(smoke())

    for title, action in [('备份一份日志', save), ('打开并校验', open_saved), ('恢复到新目录', export),
                          ('合成自检', self_check)]:
        ttk.Button(bar, text=title, command=guard(action)).pack(side='left', padx=(0, 9))
    ttk.Button(searchbar, text='查找原文', command=guard(search)).grid(row=0, column=2)
    entry.bind('<Return>', guard(search))
    show('请选择已停止写入的单份桌面日志，或打开之前创建的备份。\n\n'
         '没有自动采集，不会向模型发送消息。文件上限 64 MiB。\n'
         '备份包含历史事件，未加密，请只保存在你控制的私有目录。\n\n'
         '首次试用可点击「合成自检」，无需选择任何真实会话。')
    if probe:
        root.update_idletasks()
        bar.winfo_children()[-1].invoke()
        if not output.get('1.0', 'end').startswith('通过：'):
            raise RuntimeError('desktop self-check failed')
        root.destroy()
        return
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description='W11 manual offline snapshot viewer')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--self-test', action='store_true')
    group.add_argument('--test-ui', action='store_true')
    group.add_argument('--version', action='version', version=VERSION)
    args = parser.parse_args()
    if args.self_test:
        print(smoke())
    else:
        window(probe=args.test_ui)
        if args.test_ui:
            print('PASS desktop UI + synthetic round trip')


if __name__ == '__main__':
    main()
