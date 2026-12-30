import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from shared.core import MEDIA

BG, BAR, FACE, LINE = '#161819', '#202324', '#2c3031', '#414647'
TEXT, MUTED, MINT, SAND, RED = '#f1f4f2', '#aab5b4', '#83e1b6', '#f7bc7c', '#fa968d'
FONT = ('Segoe UI', 10)
ICONS = {}


def label(parent, text, color=TEXT, font=FONT):
    return tk.Label(parent, text=text, bg=parent['bg'], fg=color, font=font, anchor='w')


def button(parent, text, icon, callback, tip='', accent=False):
    color = '#235a48' if accent else FACE
    control = tk.Button(parent, text=('  ' + text if text else ''), image=ICONS[icon], compound='left',
                        font=FONT, bd=0, bg=color, fg=TEXT, activebackground=LINE, activeforeground=TEXT,
                        padx=10, pady=7, cursor='hand2', command=callback, relief='flat')
    if tip:
        def enter(_):
            hint = tk.Toplevel(control)
            hint.overrideredirect(True)
            hint.geometry(f'+{control.winfo_rootx()}+{control.winfo_rooty()+control.winfo_height()+3}')
            tk.Label(hint, text=tip, fg=BG, bg=TEXT, padx=8, pady=4).pack()
            control.hint = hint
        def leave(_):
            if getattr(control, 'hint', None):
                control.hint.destroy()
                control.hint = None
        control.bind('<Enter>', enter)
        control.bind('<Leave>', leave)
        control.bind('<ButtonPress>', leave)
    return control


def row(parent, bg=BAR, padx=0, pady=0):
    frame = tk.Frame(parent, bg=bg, padx=padx, pady=pady)
    frame.pack(fill='x')
    return frame


def field(parent, value, size=18):
    entry = tk.Entry(parent, bg=BG, fg=TEXT, font=('Consolas', 11), bd=0, width=size,
                     insertbackground=MINT, selectbackground='#386554', relief='flat')
    entry.insert(0, str(value))
    return entry


def text_field(parent, value, height):
    box = tk.Text(parent, width=54, height=height, font=FONT, bg=BG, fg=TEXT, insertbackground=MINT,
                  bd=0, padx=8, pady=5, wrap='word', undo=True)
    box.insert('1.0', value)
    return box


def dialog(parent, title):
    window = tk.Toplevel(parent, bg=BAR, padx=18, pady=12)
    window.title(title)
    window.transient(parent)
    window.grab_set()
    window.geometry(f'+{max(0,parent.winfo_rootx()+45)}+{max(0,parent.winfo_rooty()+12)}')
    return window


def details(parent, title, pairs, texts, callback, file_key=None):
    window = dialog(parent, title)
    fields, notes = {}, {}
    grid = row(window)
    for index, (key, name, value) in enumerate(pairs):
        column = index % 2 * 2
        label(grid, name, MUTED).grid(row=index//2, column=column, sticky='w', padx=(0, 8), pady=4)
        options = {'speech': ('vad','subtitles','off'), 'curve': ('qsin','tri')}
        if key in options:
            fields[key] = ttk.Combobox(grid, values=options[key], state='readonly', width=19)
            fields[key].set(value)
        else:
            fields[key] = field(grid, value, 21)
        fields[key].grid(row=index//2, column=column+1, padx=(0, 12), ipady=4, sticky='ew')
    for key, name, value, height in texts:
        label(window, name, MUTED).pack(fill='x', pady=(7, 2))
        notes[key] = text_field(window, value, height)
        notes[key].pack(fill='x')
    bottom = row(window, pady=9)
    def files():
        multiple = file_key == 'sources'
        if multiple:
            paths = filedialog.askopenfilenames(parent=window, filetypes=[('Audio', ' '.join('*'+ext for ext in sorted(MEDIA)))])
            if not paths:
                return
            value = '\n'.join(paths)
        else:
            value = filedialog.askopenfilename(parent=window, filetypes=[('SRT / VTT', '*.srt *.vtt')])
            if not value:
                return
            fields['speech'].set('subtitles')
        notes[file_key].delete('1.0', 'end')
        notes[file_key].insert('1.0', value)
    def accept():
        try:
            callback({**{key: entry.get().strip() for key, entry in fields.items()},
                      **{key: entry.get('1.0', 'end-1c').strip() for key, entry in notes.items()}})
            window.destroy()
        except Exception as error:
            messagebox.showerror('Проверьте параметры', str(error), parent=window)
    if file_key:
        button(bottom, 'Выбрать файлы', 'folder-open', files).pack(side='left')
    button(bottom, 'Сохранить', 'save', accept, accent=True).pack(side='right')
    window.bind('<Escape>', lambda _: window.destroy())
    return window
