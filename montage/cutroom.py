import os
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from montage.conform import render, transition
from shared.core import HOME, check
from montage.edit import MUSIC, SHAPES, approve, approved, choose, folder, project, scan
from montage.rushes import initialize
from shared.ui import BG, MINT, MUTED, SAND, button, details, dialog, field, label, row, text_field


class CutRoom:
    def __init__(self, studio):
        self.studio = studio
        window = self.window = dialog(studio.main, 'Монтаж сцен  /  Astra')
        window.protocol('WM_DELETE_WINDOW', lambda: None if studio.busy else window.destroy())
        self.root, self.cuts, self.number = None, [], None
        head = row(window, pady=4)
        for title, icon, callback in [('Из папки', 'film', self.create), ('Открыть', 'folder-open', self.open),
                                     ('Порядок и промпты', 'file-json', self.manifest), ('Анализ', 'scan-line', self.scan),
                                     ('Папка проекта', 'folder', lambda: os.startfile(self.location())),
                                     ('', 'book-open', lambda: os.startfile(HOME / 'montage/README_RU.md'))]:
            button(head, title, icon, callback).pack(side='left', padx=3)
        self.caption = label(window, 'Выберите папку роликов или откройте reel.json. Исходники сохраняются.', MINT)
        self.caption.pack(fill='x', pady=5)
        box = tk.Frame(window, bg=BG)
        box.pack(fill='both', expand=True)
        columns = [('id', '№', 45), ('clips', 'Стык', 330), ('shape', 'Приём', 96), ('sound', 'Звук', 112),
                   ('music', 'Музыка', 80), ('state', 'Приёмка', 126)]
        self.table = ttk.Treeview(box, columns=[key for key, _, _ in columns], show='headings', height=5, selectmode='browse')
        for key, title, width in columns:
            self.table.heading(key, text=title, anchor='w')
            self.table.column(key, width=width, minwidth=38, stretch=key == 'clips')
        scroll = ttk.Scrollbar(box, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.table.pack(fill='both', expand=True)
        self.table.bind('<<TreeviewSelect>>', self.select)
        self.facts = text_field(window, '', 5)
        self.facts.configure(state='disabled')
        self.facts.pack(fill='both', expand=True, pady=6)
        self.fields = {}
        grid = row(window, pady=2)
        options = {'shape': SHAPES, 'curve': ('qsin', 'tri'), 'music': MUSIC}
        for index, (key, title) in enumerate([('a_drop', 'Снять с A · кадр.'), ('b_drop', 'Снять с B · кадр.'),
                                             ('sound_ms', 'J− / L+ · мс'), ('fade_ms', 'Фейд · мс'),
                                             ('shape', 'Изображение'), ('dip_frames', 'Dip · кадр.'),
                                             ('curve', 'Кривая'), ('music', 'Музыка')]):
            column = index % 4 * 2
            label(grid, title, MUTED).grid(row=index//4, column=column, sticky='w', padx=(0, 4), pady=4)
            control = ttk.Combobox(grid, state='readonly', values=options[key], width=10) if key in options else field(grid, '', 8)
            control.grid(row=index//4, column=column+1, padx=(0, 12), sticky='ew', ipady=3)
            self.fields[key] = control
        tools = row(window, pady=5)
        for title, icon, callback in [('Кадры A', 'film', lambda: self.frames(0)), ('Кадры B', 'film', lambda: self.frames(1)),
                                     ('Вариант', 'list-filter', self.variant), ('Перебивка', 'plus', self.cover),
                                     ('Акцент', 'music-2', self.event),
                                     ('Сохранить', 'save', self.save), ('Смотреть стык', 'play', self.preview)]:
            button(tools, title, icon, callback).pack(side='left', padx=3)
        bottom = row(window, pady=4)
        button(bottom, 'Подтвердить стык', 'circle-check', self.accept, accent=True).pack(side='left', padx=3)
        button(bottom, 'Утвердить монтаж → Музыка', 'music-2', self.lock, accent=True).pack(side='right', padx=3)
        button(bottom, 'Черновой фильм', 'clapperboard', self.rough).pack(side='right', padx=3)
        self.status = label(window, '', SAND)
        self.status.pack(fill='x')
        self.poll()

    def poll(self):
        if self.window.winfo_exists():
            self.status.configure(text=self.studio.status['text'][:100] if self.studio.busy else 'Сначала сохраните правки. После изменения стыка снова проверьте видео со звуком.')
            self.window.after(250, self.poll)

    def location(self):
        check(not self.studio.busy, 'Дождитесь завершения операции.')
        check(self.root, 'Сначала создайте или откройте монтажный проект.')
        return self.root

    def create(self):
        if self.studio.busy:
            return
        path = filedialog.askdirectory(parent=self.window, title='Папка с роликами и одноимёнными .txt')
        if path:
            parent = filedialog.askdirectory(parent=self.window, title='Где создать папку монтажного проекта?')
            if parent:
                root = Path(parent) / (Path(path).name + '_Edit')
                initialize(root, Path(path))
                self.load(root)

    def open(self):
        if self.studio.busy:
            return
        file = filedialog.askopenfilename(parent=self.window, filetypes=[('Список сцен', 'reel.json')])
        if file:
            self.load(Path(file).parent)

    def manifest(self):
        subprocess.Popen(['notepad.exe', str(self.location() / 'reel.json')])

    def load(self, root, number=1):
        self.root, self.number, self.cuts = root, None, []
        self.table.delete(*self.table.get_children())
        self.describe('')
        self.caption.configure(text=f'{root.name}   ·   Проверьте порядок и промпты в reel.json, затем нажмите «Анализ».')
        if not (root / 'cuts.json').exists():
            return
        self.reel, self.reports, self.cuts = project(root)
        total = 0
        for cut in self.cuts:
            index = cut['number']-1
            pair = ' → '.join(Path(info['file']).name for info in self.reports[index:index+2])
            data = cut['decision']
            shift = data['sound_ms']
            sound = ('J' if shift < 0 else 'L' if shift > 0 else 'Sync') + f' {shift:+g} мс'
            ready = approved(cut)
            total += int(ready)
            status = 'Принят' if ready else 'Проверить' if cut['analysis']['risks'] else 'Черновик'
            self.table.insert('', 'end', iid=str(index+1), values=(index+1, pair, data['shape'], sound, data['music'], status))
        self.caption.configure(text=f"{root.name}   ·   {len(self.reports)} сцен   ·   {self.reel['fps']} fps   ·   Принято {total} / {len(self.cuts)}")
        self.table.selection_set(str(number))
        self.table.see(str(number))

    def scan(self):
        root = self.location()
        self.studio.task(lambda notify: scan(root, notify), lambda _: self.load(root))

    def describe(self, text):
        self.facts.configure(state='normal')
        self.facts.delete('1.0', 'end')
        self.facts.insert('1.0', text)
        self.facts.configure(state='disabled')

    def fill(self, data):
        for key, control in self.fields.items():
            if key not in data:
                continue
            if isinstance(control, ttk.Combobox):
                control.set(data[key])
            else:
                control.delete(0, 'end')
                control.insert(0, str(data[key]))

    def select(self, _):
        if not self.table.selection():
            return
        self.number = int(self.table.selection()[0])
        cut = self.cuts[self.number-1]
        self.overlay = cut['decision']['cover']
        self.timing = {key: cut['decision'].get(key) for key in ('reveal_b', 'music_before_s', 'music_after_s')}
        self.fill(cut['decision'])
        lines = [cut['analysis'].get('basis', '')] + cut['analysis']['risks'][:] + [cut['decision']['note'] or cut['analysis']['check']]
        for side in (0, 1):
            index = self.number-1+side
            info, clip = self.reports[index], self.reel['clips'][index]
            words = info['words'][:16] if side else info['words'][-16:]
            lines.append(f"{'B' if side else 'A'} · {info['frames']} к. · {clip['location']} · {clip['beat']} · {clip['prompt']}")
            lines.append('Речь: ' + (''.join(word[2] for word in words) or str(info['speech'])) + '   ·   Звуки: ' +
                         str(info['events'][:5] if side else info['events'][-5:]))
        self.describe('\n'.join(lines))

    def current(self):
        self.location()
        check(self.number, 'Выполните анализ и выберите стык.')
        return self.cuts[self.number-1]

    def frames(self, side):
        self.current()
        os.startfile(folder(self.root, self.reports[self.number-1+side]) / 'frames-01.jpg')

    def variant(self):
        items = self.current()['analysis']['candidates']
        check(items, 'Нет безопасного варианта. Проверьте исходники и границы речи.')
        text = '\n'.join(f"{index}. A −{item['a_drop']} к., B −{item['b_drop']} к., звук {item['sound_ms']:+} мс, фейд {item['fade_ms']} мс"
                         for index, item in enumerate(items, 1))
        number = simpledialog.askinteger('Номер варианта', text, minvalue=1, maxvalue=len(items), parent=self.window)
        if number:
            self.fill(items[number-1])

    def cover(self):
        self.current()
        path = filedialog.askopenfilename(parent=self.window, title='Видео перебивки · используется без его звука')
        if not path:
            return
        data = {'file': path}
        for key, title in [('start', 'С какого кадра?'), ('before', 'Сколько кадров до стыка?'), ('after', 'Сколько кадров после?')]:
            value = simpledialog.askinteger('Перебивка', title, parent=self.window, minvalue=0 if key == 'start' else 1,
                                            initialvalue=0 if key == 'start' else 12)
            if value is None:
                return
            data[key] = value
        self.overlay = data
        self.fill({'shape': 'cover', 'dip_frames': 0})

    def event(self):
        self.current()
        pairs = [(key, title, '' if self.timing[key] is None else self.timing[key]) for key, title in
                 [('reveal_b', 'Кадр события в B'), ('music_before_s', 'Музыка до · с'), ('music_after_s', 'Музыка после · с')]]
        def update(values):
            self.timing = {key: (int(value) if key == 'reveal_b' else float(value.replace(',', '.'))) if value else None
                           for key, value in values.items()}
        panel = details(self.window, 'Привязка музыки · пустое поле = автоматически', pairs, [], update)
        panel.bind('<Destroy>', lambda event: self.window.grab_set() if event.widget == panel else None)

    def changes(self):
        cut = self.current()
        data = {key: entry.get() if isinstance(entry, ttk.Combobox) else int(entry.get()) for key, entry in self.fields.items()}
        data['cover'] = self.overlay if data['shape'] == 'cover' else None
        data.update(self.timing)
        transition(data)
        return {key: value for key, value in data.items() if value != cut['decision'].get(key)}

    def save(self):
        changes = self.changes()
        if changes:
            number = self.number
            choose(self.root, number, changes)
            self.load(self.root, number)

    def preview(self):
        number = self.number
        self.save()
        self.studio.task(lambda notify: render(self.root, 'preview', number, notify), os.startfile)

    def accept(self):
        check(not self.changes(), 'Сохраните и проверьте изменённый стык.')
        note = simpledialog.askstring('Приёмка после просмотра со звуком', 'Что связывает эти планы? Что слышно до и после?', parent=self.window)
        if note:
            approve(self.root, self.number, note)
            self.load(self.root, min(len(self.cuts), self.number+1))

    def rough(self):
        self.save()
        self.studio.task(lambda notify: render(self.root, 'rough', notify=notify), os.startfile)

    def lock(self):
        check(not self.changes(), 'Есть несохранённые правки.')
        def done(path):
            self.window.destroy()
            self.studio.attach(path.parent / 'Score')
        if messagebox.askyesno('Утверждение монтажа', 'Собрать мастер и открыть новый музыкальный проект? Генераций не будет.', parent=self.window):
            self.studio.task(lambda notify: render(self.root, 'lock', notify=notify), done)
