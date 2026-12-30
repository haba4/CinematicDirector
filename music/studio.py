import copy
import json
import os
import queue
import threading
import tkinter as tk
import winsound
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from shared.core import HOME, RATE, check, clock, ff, load, new_project, probe, read, save, seconds
from music.delivery import render
from music.direction import bank, cue, effect, pin_sources, project_plan, provider, validate
from shared.listening import analyze, raw_args, reviews, verdict
from music.score import inspect_sources
from music.spotting import make_draft
from shared.ui import BAR, BG, FACE, FONT, ICONS, LINE, MINT, MUTED, RED, SAND, TEXT, button, details, dialog, field, label, row, text_field


class Studio:
    def __init__(self, main):
        self.main = main
        main.title('Cinematic Director')
        main.configure(bg=BG)
        main.geometry(f'{min(main.winfo_screenwidth()-50,1280)}x{min(main.winfo_screenheight()-100,820)}')
        main.minsize(970, 600)
        main.protocol('WM_DELETE_WINDOW', self.close)
        main.report_callback_exception = lambda _, error, trace: messagebox.showerror('Cinematic Director', str(error), parent=main)
        for path in (HOME/'shared/icons').glob('*.png'):
            ICONS[path.stem] = tk.PhotoImage(file=str(path))
        main.iconphoto(True, ICONS['audio-lines'])
        style = ttk.Style(main)
        style.theme_use('clam')
        style.configure('Treeview', font=FONT, background=BG, foreground=TEXT, fieldbackground=BG, rowheight=31, borderwidth=0)
        style.map('Treeview', background=[('selected', '#284b40')], foreground=[('selected', TEXT)])
        style.configure('Treeview.Heading', foreground=MUTED, background=BAR, font=FONT, relief='flat', padding=5)
        style.map('Treeview.Heading', background=[('active', FACE)])
        style.configure('Horizontal.TProgressbar', background=MINT, troughcolor=BG, borderwidth=0)
        self.root, self.project, self.analysis = None, None, None
        self.pending = queue.Queue()
        self.busy = False
        self.history = []
        self.zoom, self.focus_time = 1, 0
        head = row(main, BAR, 16, 12)
        tk.Label(head, bg=BAR, image=ICONS['audio-lines']).pack(side='left', padx=(0, 10))
        label(head, 'Cinematic Director', TEXT, ('Segoe UI Semibold', 15)).pack(side='left')
        for text, icon, action, tip in [('', 'book-open', lambda: os.startfile(HOME/'music/README_RU.md'), 'Руководство по музыке и SFX'),
            ('Монтаж сцен', 'scissors', self.cut_room, 'Собрать отдельные ролики до музыкальной разметки'),
            ('Открыть', 'folder-open', self.open, ''), ('Новый проект', 'file-plus-2', self.create, '')]:
            button(head, text, icon, action, tip).pack(side='right', padx=3)
        header = row(main, BG, 16, 10)
        self.title = label(header, 'Нет открытого фильма', TEXT, ('Segoe UI Semibold', 12))
        self.title.pack(side='left', fill='x', expand=True)
        self.meta = label(header, '', MINT, ('Consolas', 11))
        self.meta.pack(side='right')
        self.body = tk.Frame(main, bg=BG)
        self.body.pack(fill='both', expand=True, padx=16)
        controls = row(self.body, BAR, 6, 6)
        self.controls = []
        def tool(parent, text, icon, action, tip='', side='left', accent=False):
            control = button(parent, text, icon, action, tip, accent)
            control.pack(side=side, padx=2)
            self.controls.append(control)
        tool(controls, 'Анализ', 'scan-line', self.analysis_task)
        tool(controls, 'Разметка', 'scissors', self.draft)
        tool(controls, 'Микс', 'sliders-horizontal', self.settings)
        tool(controls, 'Lumean', 'cloud-upload', self.orders)
        tool(controls, '', 'package-open', self.pin, 'Закрепить полученные записи Lumean')
        tool(controls, 'Приёмка', 'headphones', self.review)
        tool(controls, '', 'zoom-in', lambda: self.scale(2), 'Приблизить шкалу', 'right')
        tool(controls, '', 'zoom-out', lambda: self.scale(0.5), 'Отдалить шкалу', 'right')
        self.time = label(controls, clock(0), SAND, ('Consolas', 12))
        self.time.pack(side='right', padx=10)
        self.canvas = tk.Canvas(self.body, height=175, highlightthickness=0, bg=BG)
        self.canvas.pack(fill='x', pady=(6, 8))
        self.canvas.bind('<Configure>', lambda _: self.draw())
        self.canvas.bind('<Button-1>', self.seek)
        self.canvas.bind('<MouseWheel>', lambda event: self.scale(2 if event.delta>0 else 0.5))
        actions = row(self.body, BAR, 6, 5)
        tool(actions, 'Музыка', 'music-2', lambda: self.editor('music'), accent=True)
        tool(actions, 'Эффект', 'plus', lambda: self.editor('sfx'))
        tool(actions, '', 'pencil', self.editor, 'Изменить окно')
        tool(actions, '', 'copy', self.duplicate, 'Копия в точке курсора')
        tool(actions, '', 'trash-2', self.remove, 'Убрать выбранные окна')
        tool(actions, '', 'undo-2', self.undo, 'Отменить правку')
        self.count = label(actions, '0 окон', MUTED)
        self.count.pack(side='right', padx=8)
        table = tk.Frame(self.body, bg=BG)
        table.pack(fill='both', expand=True)
        titles = [('type', 'Слой', 92), ('title', 'Сцена', 250), ('start', 'Вход', 130), ('end', 'Выход', 130),
                  ('duration', 'Длина', 88), ('level', 'Уровень', 86), ('src', 'Материал', 150)]
        self.list = ttk.Treeview(table, columns=[key for key, _, _ in titles], show='headings', height=5)
        for key, title, width in titles:
            self.list.heading(key, text=title, anchor='w')
            self.list.column(key, width=width, stretch=key in ('title','src'), minwidth=60)
        self.list.tag_configure('sfx', foreground=SAND)
        self.list.tag_configure('draft', foreground=MUTED)
        scroll = ttk.Scrollbar(table, command=self.list.yview)
        self.list.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.list.pack(fill='both', expand=True)
        self.list.bind('<<TreeviewSelect>>', self.select)
        self.list.bind('<Double-1>', lambda _: self.editor())
        self.list.bind('<Delete>', lambda _: self.remove())
        bottom = row(self.body, BAR, 7, 9)
        self.left, self.right = field(bottom, clock(0), 13), field(bottom, clock(0), 13)
        for entry in (self.left, self.right):
            entry.pack(side='left', padx=3, ipady=6)
        tool(bottom, 'Просмотр', 'play', self.preview)
        tool(bottom, 'Мастер MKV', 'clapperboard', lambda: self.export(False), side='right', accent=True)
        tool(bottom, 'WAV', 'file-audio', lambda: self.export(True), side='right')
        tool(bottom, '', 'folder', lambda: os.startfile(self.root), 'Папка проекта', 'right')
        foot = row(main, BG, 16, 9)
        self.progress = ttk.Progressbar(foot, mode='indeterminate', length=140)
        self.progress.pack(side='right', padx=5)
        self.status = label(foot, 'Готово', MUTED)
        self.status.pack(fill='x')
        self.enable()
        self.main.after(100, self.process)

    def close(self):
        if self.busy:
            messagebox.showinfo('Выполняется операция', 'Дождитесь завершения операции.')
        else:
            winsound.PlaySound(None, 0)
            self.main.destroy()

    def enable(self):
        for control in self.controls:
            control.configure(state='normal' if self.project and not self.busy else 'disabled')

    def task(self, action, done):
        if self.busy:
            return
        self.busy = True
        self.enable()
        self.progress.start(10)
        self.status.configure(text='Обработка…', fg=MUTED)
        def worker():
            try:
                value = action(lambda message: self.pending.put(('status', message)))
                self.pending.put(('done', (done, value)))
            except Exception as error:
                self.pending.put(('error', str(error)))
        threading.Thread(target=worker, daemon=True).start()

    def process(self):
        self.main.after(100, self.process)
        while not self.pending.empty():
            kind, value = self.pending.get()
            if kind == 'status':
                self.status.configure(text=value)
                continue
            self.busy = False
            self.enable()
            self.progress.stop()
            if kind == 'error':
                self.status.configure(text='Операция остановлена', fg=RED)
                messagebox.showerror('Cinematic Director', value)
            else:
                self.status.configure(text='Готово', fg=MINT)
                callback, result = value
                callback(result)

    def cut_room(self):
        if not self.busy:
            from montage.cutroom import CutRoom
            CutRoom(self)

    def create(self):
        if self.busy:
            return
        movie = filedialog.askopenfilename(title='Исходный фильм', filetypes=[('Видео', '*.mp4 *.mkv *.mov *.webm *.m4v *.avi'), ('Все файлы','*')])
        if not movie:
            return
        tracks = [stream for stream in probe(movie)['streams'] if stream['codec_type'] == 'audio']
        check(tracks, 'В фильме нет аудиодорожек.')
        number = 0
        if len(tracks) > 1:
            choices = '\n'.join(f"{index}: {track['codec_name']} · {track['channels']} ch · {track.get('tags',{}).get('language','')} {track.get('tags',{}).get('title','')}" for index, track in enumerate(tracks))
            number = simpledialog.askinteger('Исходный микс', choices, initialvalue=0, minvalue=0, maxvalue=len(tracks)-1)
            if number is None:
                return
        location = filedialog.askdirectory(title='Папка для проекта')
        if location:
            root = Path(location)/f'{Path(movie).stem}_CMD'
            new_project(root, movie, number)
            self.attach(root)

    def open(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(title='Открыть проект', filetypes=[('Проект','project.json')])
        if path:
            self.attach(Path(path).parent)

    def attach(self, root):
        project = load(root)
        validate(project)
        self.project, self.root = project, root
        self.seams = read(root/'seams.json') if (root/'seams.json').is_file() else []
        self.analysis = read(root/'analysis.json') if (root/'analysis.json').exists() else None
        self.history.clear()
        self.zoom, self.focus_time = 1, 0
        movie = project['movie']
        self.title.configure(text=Path(movie['source']).name[:58])
        self.meta.configure(text=f"{movie['layout']}   ·   {clock(movie['duration'])}")
        self.enable()
        self.refresh()
        self.set_window(0, min(movie['duration'], 25))

    def commit(self, project, remember=True):
        validate(project)
        save(self.root/'project.json', project)
        if remember:
            self.history = self.history[-29:] + [self.project]
        self.project = project
        self.refresh()
        self.status.configure(text='Проект сохранён', fg=MINT)

    def refresh(self):
        self.list.delete(*self.list.get_children())
        items = self.project['cues']
        for index, item in sorted(enumerate(items), key=lambda pair: seconds(pair[1]['start'])):
            start, end = seconds(item['start']), seconds(item['end'])
            kind = item.get('kind','music')
            origin = 'Черновик' if item.get('draft') else ('Lumean' if not item['sources'] else f"Источники: {len(item['sources'])}")
            self.list.insert('', 'end', iid=str(index), tags=('draft' if item.get('draft') else kind,),
                             values=('SFX' if kind=='sfx' else 'Музыка', item['title'], clock(start), clock(end),
                                     f'{end-start:.2f} с', f"{item['gain_db']:+.1f} дБ", origin))
        self.count.configure(text=f"Окон: {len(items)}    ·    Черновиков: {sum(bool(item.get('draft')) for item in items)}")
        self.draw()

    def set_window(self, start, end):
        for entry, value in ((self.left, start), (self.right, end)):
            entry.delete(0, 'end')
            entry.insert(0, clock(value))

    def selected(self):
        selection = self.list.selection()
        check(len(selection) == 1, 'Выберите одно окно.')
        return int(selection[0])

    def select(self, _):
        if len(self.list.selection()) == 1:
            item = self.project['cues'][self.selected()]
            self.focus_time = seconds(item['start'])
            self.set_window(max(0, self.focus_time-2), min(self.project['movie']['duration'], seconds(item['end'])+2))
            self.draw()

    def scale(self, ratio):
        self.zoom = min(256, max(1, self.zoom*ratio))
        self.draw()

    def seek(self, event):
        if not self.project:
            return
        self.focus_time = max(0, min(self.project['movie']['duration'], self.begin+(event.x-94)/self.pixels))
        self.set_window(max(0,self.focus_time-3), min(self.project['movie']['duration'],self.focus_time+17))
        self.draw()

    def draw(self):
        canvas = self.canvas
        canvas.delete('all')
        width = max(120, canvas.winfo_width())
        for name, pos, color in [('Оригинал', 30, MUTED), ('Музыка', 82, MINT), ('Эффекты', 128, SAND)]:
            canvas.create_rectangle(94,pos,width,pos+41,fill=BAR,outline='')
            canvas.create_text(5,pos+20,text=name,font=FONT,fill=color,anchor='w')
        if not self.project:
            return
        duration = self.project['movie']['duration']
        span = duration / self.zoom
        self.begin = min(max(0,self.focus_time - span/2),duration-span)
        self.pixels = (width-94)/span
        def axis(value):
            return 94+(value-self.begin)*self.pixels
        self.time.configure(text=clock(self.focus_time))
        ticks = max(1,int((width-94)/135))
        for index in range(ticks):
            moment = self.begin + span*index/ticks
            canvas.create_text(axis(moment),12,text=clock(moment)[:11],anchor='w',font=('Consolas',9),fill=MUTED)
            canvas.create_line(axis(moment),24,axis(moment),169,fill=LINE)
        if self.analysis:
            levels = self.analysis['levels_db']
            for pixel in range(94,width):
                index = int((self.begin+(pixel-94)/self.pixels)*4)
                level = max(levels[index:index+max(1,round(4/self.pixels))], default=-90)
                height = min(18,max(0,(level+60)*0.32))
                canvas.create_line(pixel,50-height,pixel,50+height,fill='#89948f')
            for start,end in self.analysis['speech']:
                if axis(end)>94 and axis(start)<width:
                    canvas.create_line(max(94,axis(start)),72,axis(end),72,fill=SAND,width=3)
        previous_label = 0
        for seam in self.seams:
            line = axis(seam['sample']/RATE)
            if 94 <= line <= width:
                canvas.create_line(line, 27, line, 70, fill=MINT, dash=(3, 3))
                if line-previous_label >= 50:
                    shift = seam['decision']['sound_ms']
                    kind = 'J' if shift < 0 else 'L' if shift > 0 else '·'
                    canvas.create_text(line+3, 36, text=f"{kind}{seam['number']}", anchor='w', fill=MINT, font=('Consolas', 9))
                    previous_label = line
            marker = axis(seam.get('event_sample', seam['sample'])/RATE)
            if 94 <= marker <= width:
                canvas.create_polygon(marker-4, 78, marker+4, 78, marker, 73, fill=SAND)
        for index,item in enumerate(self.project['cues']):
            start,end = max(94,axis(seconds(item['start']))),min(width,axis(seconds(item['end'])))
            if end<=start:
                continue
            pos,color = (130,'#794e2e') if item.get('kind')=='sfx' else (84,'#24644e')
            canvas.create_rectangle(start,pos,max(start+2,end-1),pos+36,fill=LINE if item.get('draft') else color,
                                    outline=MINT if str(index) in self.list.selection() else BG)
            if end-start > 65:
                canvas.create_text(start+5,pos+17,text=item['title'][:int((end-start-10)//10)],anchor='w',fill=TEXT,font=FONT)
        cursor = axis(self.focus_time)
        canvas.create_line(cursor,22,cursor,171,fill='#ff9181',width=2)
        canvas.create_polygon(cursor-5,21,cursor+5,21,cursor,29,fill='#ff9181')

    def analysis_task(self):
        def done(result):
            self.analysis = result
            self.draw()
            self.status.configure(text=f"Интервалов речи: {len(result['speech'])} · {result['mode']}")
        self.task(lambda notify: analyze(self.root, self.project, notify), done)

    def draft(self):
        def done(scenes):
            self.analysis = read(self.root/'analysis.json')
            self.commit({**self.project, 'cues': scenes})
        self.task(lambda notify: make_draft(self.root, self.project, notify), done)

    def settings(self):
        mix = self.project['mix']
        fields = [('music_lufs', 'Музыка, LUFS'), ('duck_db', 'Под речью, −дБ'), ('attack', 'Атака, с'),
                  ('release', 'Возврат, с'), ('ceiling', 'Предел, dBTP'), ('speech', 'Режим речи')]
        def update(values):
            changed = copy.deepcopy(self.project)
            changed['palette'] = values.pop('palette')
            check(values['speech'] in ('vad','subtitles','off'), 'Режим речи: vad / subtitles / off')
            if values['speech'] == 'subtitles':
                check((self.root/values['subtitles']).is_file(), 'Выберите SRT или VTT.')
            changed['mix'] = {key: value if key in ('speech','subtitles') else float(value.replace(',','.')) for key,value in values.items()}
            self.commit(changed)
            self.analysis_task()
        details(self.main, 'Партитура и сведение', [(key, title, mix[key]) for key,title in fields],
                [('palette','Общий музыкальный язык',self.project['palette'],5),
                 ('subtitles','SRT / VTT',mix['subtitles'],2)], update, 'subtitles')

    def editor(self, kind=None):
        if not self.project or self.busy:
            return
        project = copy.deepcopy(self.project)
        if not kind:
            index = self.selected()
            item = project['cues'][index]
            kind = item.get('kind','music')
        else:
            start = self.focus_time
            end = min(self.project['movie']['duration'], start + (3 if kind == 'sfx' else 24))
            item = effect('Эффект',start,end) if kind=='sfx' else cue('Новая тема',start,end)
            index = len(project['cues'])
            project['cues'].append(item)
        lines = [source if isinstance(source,str) else json.dumps(source,ensure_ascii=False) for source in item['sources']]
        pairs = [('title','Название',item['title']),('gain_db','Уровень, дБ',item['gain_db']),
                 ('start','Вход',clock(seconds(item['start']))),('end','Выход',clock(seconds(item['end']))),
                 ('fade_in','Нарастание, с',item['fade_in']),('fade_out','Затухание, с',item['fade_out']),
                 ('pan','Панорама ±1',item.get('pan',0)),('curve','Кривая',item['curve'])]
        if kind=='music':
            pairs.append(('overlap','Перекрытие, с',item['overlap']))
        else:
            pairs.append(('source_offset','Срез начала, с',item.get('source_offset',0)))
        def update(values):
            item.pop('draft',None)
            item['sources'] = [json.loads(line) if line.startswith('{') else line for line in
                               (line.strip() for line in values.pop('sources').splitlines()) if line]
            item['envelope'] = json.loads(values.pop('envelope') or '[]')
            for key, value in values.items():
                if key in ('title','curve','brief'):
                    item[key] = value
                elif key in ('start','end'):
                    if value != clock(seconds(item[key])):
                        item[key] = seconds(value)
                else:
                    item[key] = float(value.replace(',','.'))
            check(item['title'], 'Не задано название.')
            project_plan({**project,'cues':[item]})
            self.commit(project)
            self.list.selection_set(str(index))
            self.list.see(str(index))
        details(self.main, 'Музыкальное окно' if kind=='music' else 'Звуковой эффект', pairs,
                [('brief','Описание для Lumean',item['brief'],3), ('sources','Локальные файлы · приоритет над Lumean', '\n'.join(lines),3),
                 ('envelope','Автоматизация уровня · [секунда, дБ]',json.dumps(item['envelope']),2)],update,'sources')

    def remove(self):
        if self.busy or not self.list.selection():
            return
        selected = set(map(int,self.list.selection()))
        self.commit({**self.project, 'cues':[item for index,item in enumerate(self.project['cues']) if index not in selected]})

    def duplicate(self):
        item = copy.deepcopy(self.project['cues'][self.selected()])
        end = self.focus_time + seconds(item['end']) - seconds(item['start'])
        item.update(start=self.focus_time, end=end, title=item['title']+' · повтор')
        self.commit({**self.project,'cues':self.project['cues']+[item]})

    def undo(self):
        if self.history:
            self.commit(self.history.pop(),False)

    def pin(self):
        def done(result):
            changed, count = result
            if count:
                self.commit(changed)
            self.status.configure(text=f'Закреплено фраз и эффектов: {count}')
        self.task(lambda notify:pin_sources(self.root,self.project),done)

    def orders(self):
        def display(states):
            if not states:
                messagebox.showinfo('Lumean', 'Нет готовых к заказу окон.')
                return
            window = dialog(self.main,'Lumean · план заказов')
            folder = bank(self.root,self.project)/'audio'
            plans = read(self.root/'plans/spotting.json')['batches']
            selected = tk.StringVar(value='Все партии')
            selector = ttk.Combobox(window, state='readonly',width=50, textvariable=selected,
                                    values=['Все партии']+[f'{index+1}. {Path(path).stem}' for index,path in enumerate(plans)])
            selector.pack(fill='x',pady=6)
            summary = label(window, '', MINT)
            summary.pack(fill='x',pady=(4,8))
            body = text_field(window,'',16)
            body.configure(width=84)
            body.pack(fill='both', expand=True)
            def scope():
                index = selector.current()
                return list(range(len(states))) if index==0 else [index-1]
            def refresh(_=None):
                rows = []
                for index in scope():
                    statuses = states[index]['statuses']
                    for request in read(self.root/plans[index])['items']:
                        payload = request['payload']
                        data = payload['task_data']
                        duration = data.get('duration_seconds') or data['music_length_ms']/1000
                        rows.append(f"{payload['task_type'].upper()}  {duration:g} c   {statuses[request['id']]}   {request['id']}\n{data.get('prompt') or data['text']}")
                summary.configure(text=f"Уникальных заявок: {len(rows)}   ·   Новых: {sum(len(states[number]['new']) for number in scope())}")
                body.configure(state='normal')
                body.delete('1.0','end')
                body.insert('1.0','\n\n'.join(rows))
                body.configure(state='disabled')
            def execute(paid):
                count = sum(len(states[number]['new']) for number in scope())
                if paid and not count:
                    messagebox.showinfo('Нет новых заказов','Используйте «Получить».',parent=window)
                    return
                if paid and not messagebox.askyesno('Платная генерация', f'Отправить {count} новых платных заказов в Lumean?\nСписание по тарифу аккаунта. Изображение и исходный звук фильма не отправляются.', default='no',parent=window):
                    return
                batch = selector.current()
                window.destroy()
                def perform(notify):
                    provider(self.root,self.project,'produce' if paid else 'fetch',notify,paid,count,batch)
                    return provider(self.root,self.project,'plan',notify)
                self.task(perform,display)
            selector.bind('<<ComboboxSelected>>',refresh)
            refresh()
            footer = row(window,pady=8)
            button(footer,'Папка','folder',lambda:os.startfile(folder)).pack(side='left')
            button(footer,'Заказать платно','cloud-upload',lambda:execute(True)).pack(side='right')
            button(footer,'Получить','cloud-download',lambda:execute(False),accent=True).pack(side='right',padx=6)
        self.task(lambda notify:provider(self.root,self.project,'plan',notify),display)

    def review(self):
        self.task(lambda notify:inspect_sources(self.root,self.project,notify),self.review_panel)

    def review_panel(self, report):
        records = report['assets']
        if report['missing']:
            messagebox.showwarning('Не все материалы доступны','\n'.join(report['missing'][:4]))
        if not records:
            if not report['missing']:
                messagebox.showinfo('Приёмка','Нет готовых записей.')
            return
        window = dialog(self.main,'Приёмка · отсутствие посторонних голосов')
        title = label(window,'',MINT,('Segoe UI Semibold',12))
        title.pack(fill='x',pady=4)
        table = ttk.Treeview(window,columns=('name','time','alerts','status'),show='headings',height=8)
        for key,name,width in [('name','Запись',340),('time','Длина',90),('alerts','Отметки',95),('status','Решение',130)]:
            table.heading(key,text=name,anchor='w')
            table.column(key,width=width)
        table.pack(fill='x',pady=4)
        log = text_field(window,'',6)
        log.pack(fill='x')
        def populate():
            table.delete(*table.get_children())
            decisions = reviews(self.root)
            count = 0
            for index,info in enumerate(records):
                source = Path(info['source'])
                status = decisions.get(info['sha256'],{}).get('decision')
                count += status == 'instrumental'
                name = source.parent.name+'/'+source.name if source.name.startswith('audio-') else source.name
                table.insert('','end',iid=str(index),values=(name,f"{info['duration']:.2f} с",len(info['alerts']),
                             {'instrumental':'Принято','reject':'Отклонено'}.get(status,'Ожидает')))
            title.configure(text=f'Принято {count} из {len(records)}')
        def current():
            return records[int(table.selection()[0])]
        def stop():
            winsound.PlaySound(None,0)
        def play():
            stop()
            info = current()
            path = self.root/'cache'/'audition.wav'
            ff(*raw_args(info['pcm']),'-c:a','pcm_s16le',path)
            winsound.PlaySound(str(path),winsound.SND_FILENAME|winsound.SND_ASYNC)
        def describe(_):
            stop()
            if not table.selection():
                return
            info = current()
            log.configure(state='normal')
            log.delete('1.0','end')
            log.insert('1.0',f"{info['source']}\n{info['lufs']} LUFS   {info['peak_dbtp']} dBTP\n" +
                       ('\n'.join(f"{clock(hit['at'])}    {hit['category']}" for hit in info['alerts']) or 'Автоматических отметок нет'))
            log.configure(state='disabled')
        def decide(positive):
            info = current()
            risky = bool(info['alerts'])
            if positive:
                question = 'Вы прослушали всю запись и подтверждаете отсутствие речи, пения, хора и напевания?'
                if risky:
                    question += '\n\nЕсть отметки возможного голоса. Подтвердить, что все они ложные?'
                if not messagebox.askyesno('Подтверждение на слух',question,default='no',parent=window):
                    return
            next_id = str(min(int(table.selection()[0])+1,len(records)-1))
            verdict(self.root,info,'instrumental' if positive else 'reject',positive and risky)
            populate()
            table.selection_set(next_id)
            table.see(next_id)
        footer = row(window,pady=8)
        button(footer,'Слушать','play',play).pack(side='left')
        button(footer,'','square',stop,'Стоп').pack(side='left',padx=4)
        button(footer,'Без голоса','circle-check',lambda:decide(True),accent=True).pack(side='right')
        button(footer,'Отклонить','trash-2',lambda:decide(False)).pack(side='right',padx=6)
        table.bind('<<TreeviewSelect>>',describe)
        table.bind('<Double-1>',lambda _:play())
        window.protocol('WM_DELETE_WINDOW',lambda:(stop(),window.destroy()))
        populate()
        table.selection_set('0')

    def preview(self):
        window = (seconds(self.left.get()),seconds(self.right.get()))
        self.task(lambda notify:render(self.root,self.project,notify,preview=window),lambda path:os.startfile(path))

    def export(self, stems):
        def done(path):
            self.status.configure(text=str(path))
            os.startfile(path.parent)
        self.task(lambda notify:render(self.root,self.project,notify,stem_only=stems),done)


def launch(montage=False):
    window = tk.Tk()
    studio = Studio(window)
    if montage:
        window.after_idle(studio.cut_room)
    window.mainloop()
