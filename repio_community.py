import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog, Menu
import csv
import time
import threading
import queue
import copy
import os
import json
from pynput import mouse, keyboard
from pynput.mouse import Button, Controller as MouseController
from pynput.keyboard import Key, Controller as KeyboardController, Listener as KeyboardListener

# --- CONSTANTS ---
WINDOW_TITLE = "Repio Community v3.3"
WINDOW_SIZE = "1200x800"
HISTORY_LIMIT = 50
RECENT_FILES_FILE = "recent_files.json"

# --- UTILITIES ---

class ToolTip:
    """Class to display tooltips on hover."""
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tooltip_window = None
        self.widget.bind("<Enter>", self.show_tooltip)
        self.widget.bind("<Leave>", self.hide_tooltip)

    def show_tooltip(self, event=None):
        x, y, _, _ = self.widget.bbox("insert")
        x += self.widget.winfo_rootx() + 25
        y += self.widget.winfo_rooty() + 25

        self.tooltip_window = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        
        label = tk.Label(tw, text=self.text, justify='left',
                         background="#ffffe0", relief='solid', borderwidth=1,
                         font=("tahoma", "8", "normal"))
        label.pack(ipadx=1)

    def hide_tooltip(self, event=None):
        if self.tooltip_window:
            self.tooltip_window.destroy()
            self.tooltip_window = None

class KeySerializer:
    """Helper to convert pynput Keys to strings and back."""
    @staticmethod
    def to_string(key):
        if isinstance(key, Key):
            return str(key)
        elif hasattr(key, 'char') and key.char:
            return key.char
        else:
            return str(key)

    @staticmethod
    def from_string(key_str):
        if key_str.startswith('Key.'):
            try:
                attr = key_str.split('.')[1]
                return getattr(Key, attr)
            except:
                return None
        if len(key_str) == 1:
            return key_str
        return None

class RecentFilesManager:
    """Manages the list of recently opened files."""
    def __init__(self, filepath=RECENT_FILES_FILE, limit=10):
        self.filepath = filepath
        self.limit = limit
        self.files = self._load()

    def _load(self):
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, 'r') as f:
                    return json.load(f)
            except:
                return []
        return []

    def save(self):
        try:
            with open(self.filepath, 'w') as f:
                json.dump(self.files, f)
        except:
            pass

    def add_file(self, path):
        path = os.path.abspath(path)
        if path in self.files:
            self.files.remove(path)
        self.files.insert(0, path)
        if len(self.files) > self.limit:
            self.files = self.files[:self.limit]
        self.save()

    def get_files(self):
        return [f for f in self.files if os.path.exists(f)]

# --- LOGIC ---

class UnifiedRecorder:
    """Records both Mouse and Keyboard events."""
    def __init__(self, event_queue):
        self.event_queue = event_queue
        self.mouse_listener = None
        self.key_listener = None
        self.is_recording = False
        
    def start_recording(self):
        self.is_recording = True
        self.mouse_listener = mouse.Listener(
            on_move=self._on_move, 
            on_click=self._on_click, 
            on_scroll=self._on_scroll
        )
        self.mouse_listener.start()
        
        self.key_listener = KeyboardListener(
            on_press=self._on_key_press, 
            on_release=self._on_key_release
        )
        self.key_listener.start()

    def stop_recording(self):
        self.is_recording = False
        if self.mouse_listener:
            self.mouse_listener.stop()
            self.mouse_listener = None
        if self.key_listener:
            self.key_listener.stop()
            self.key_listener = None

    def _on_move(self, x, y):
        if self.is_recording:
            self.event_queue.put(('move', x, y, time.perf_counter()))

    def _on_click(self, x, y, button, pressed):
        if self.is_recording:
            action = 'mousedown' if pressed else 'mouseup'
            self.event_queue.put((action, x, y, button.name, time.perf_counter()))

    def _on_scroll(self, x, y, dx, dy):
        if self.is_recording:
            self.event_queue.put(('scroll', x, y, dx, dy, time.perf_counter()))

    def _on_key_press(self, key):
        if self.is_recording:
            key_str = KeySerializer.to_string(key)
            self.event_queue.put(('keydown', key_str, time.perf_counter()))

    def _on_key_release(self, key):
        if self.is_recording:
            key_str = KeySerializer.to_string(key)
            if key == Key.f6: return 
            self.event_queue.put(('keyup', key_str, time.perf_counter()))

class MacroPlayer:
    """Plays back macros with Breakpoint support."""
    def __init__(self):
        self.mouse = MouseController()
        self.keyboard = KeyboardController()
        self.is_playing = False
        self.stop_key_pressed = False
        self.pressed_buttons = set()
        self.pressed_keys = set()
        self.listener = None
        self.paused_at_breakpoint = False
        self.remaining_actions = [] # Store for continue

    def _on_play_key_press(self, key):
        if key == Key.esc:
            self.stop_key_pressed = True
            return False

    def _get_button_object(self, button_name):
        mapping = {'left': Button.left, 'right': Button.right, 'middle': Button.middle}
        return mapping.get(button_name, Button.left)

    def expand_actions(self, actions):
        """Recursively unrolls loops and includes, preserving break flags."""
        expanded = []
        i = 0
        while i < len(actions):
            action = actions[i]
            # Copy action to ensure we don't modify original, but keep flags
            action_copy = action.copy() 
            action_type = action.get('type')
            
            if action_type == 'loop_start':
                try: count = int(float(action.get('loop_count', 1)))
                except: count = 1
                loop_level = 0
                end_idx = None
                for j in range(i + 1, len(actions)):
                    if actions[j].get('type') == 'loop_start': loop_level += 1
                    elif actions[j].get('type') == 'loop_end':
                        if loop_level == 0:
                            end_idx = j
                            break
                        loop_level -= 1
                if end_idx is not None:
                    # Expand body
                    body = self.expand_actions(actions[i + 1:end_idx])
                    for _ in range(count): 
                        # Deep copy body for each iteration to allow independent state if needed
                        expanded.extend([b.copy() for b in body])
                    i = end_idx + 1
                    continue
                else: 
                    expanded.append(action_copy)
            elif action_type == 'include':
                path = action.get('file_path', '')
                if path and os.path.exists(path):
                    try:
                        inc = CSVHandler.load(path)
                        expanded.extend(self.expand_actions(inc))
                    except: pass
                expanded.append(action_copy)
            elif action_type != 'loop_end':
                expanded.append(action_copy)
            i += 1
        return expanded

    def play(self, actions, status_callback=None, on_breakpoint=None, resume=False):
        self.is_playing = True
        self.stop_key_pressed = False
        self.paused_at_breakpoint = False
        
        if not resume:
            self.pressed_buttons.clear()
            self.pressed_keys.clear()
            # If resuming, we use passed actions as is (they are already expanded)
            playback_queue = self.expand_actions(actions)
        else:
            playback_queue = actions

        self.listener = KeyboardListener(on_press=self._on_play_key_press)
        self.listener.start()

        try:
            total = len(playback_queue)
            start_time = time.perf_counter()
            current_virtual_time = 0.0

            for idx, action in enumerate(playback_queue):
                if not self.is_playing or self.stop_key_pressed: break
                
                # Check Breakpoint (Skip check if explicitly resuming from this exact line index in a GUI logic, 
                # but here we simplify: if resuming, we are passed the list starting NEXT.
                # So if it has is_breakpoint, it's a new one).
                if action.get('is_breakpoint') == 'True' or action.get('is_breakpoint') is True:
                     # Stop execution
                     self.paused_at_breakpoint = True
                     self.remaining_actions = playback_queue[idx+1:] # Store rest
                     if on_breakpoint: on_breakpoint(idx)
                     return # Exit play loop

                if status_callback and idx % 20 == 0:
                     msg = f"Running: {idx + 1}/{total} (Esc to Stop)"
                     if resume: msg += " [Resumed]"
                     status_callback(msg)

                # Timing Logic
                delay_ms = float(action.get('delay_ms', 0))
                if delay_ms > 0:
                    delay_sec = delay_ms / 1000.0
                    current_virtual_time += delay_sec
                    target = start_time + current_virtual_time
                    while True:
                        now = time.perf_counter()
                        if now >= target: break
                        if self.stop_key_pressed: break
                        if target - now > 0.015: time.sleep(0.01)

                self._execute_single_action(action)
                
        except Exception as e:
            if status_callback: status_callback(f"Error: {e}")
            print(e)
        finally:
            if not self.paused_at_breakpoint:
                self._cleanup()
                if status_callback:
                    status_callback("Stopped" if self.stop_key_pressed else "Completed")

    def _execute_single_action(self, action):
        atype = action.get('type')
        try:
            if action.get('x') and action.get('y'):
                x, y = int(float(action['x'])), int(float(action['y']))
                self.mouse.position = (x, y)
        except: pass

        if atype == 'mousedown':
            btn = self._get_button_object(action.get('button', 'left'))
            self.mouse.press(btn)
            self.pressed_buttons.add(action.get('button', 'left'))
        elif atype == 'mouseup':
            btn = self._get_button_object(action.get('button', 'left'))
            self.mouse.release(btn)
            if action.get('button', 'left') in self.pressed_buttons:
                self.pressed_buttons.remove(action.get('button', 'left'))
        elif atype == 'click':
            btn = self._get_button_object(action.get('button', 'left'))
            self.mouse.click(btn)
        elif atype == 'scroll':
            try: self.mouse.scroll(int(float(action.get('dx', 0))), int(float(action.get('dy', 0))))
            except: pass
        elif atype == 'keydown':
            key = KeySerializer.from_string(action.get('key_code', ''))
            if key:
                self.keyboard.press(key)
                self.pressed_keys.add(action.get('key_code', ''))
        elif atype == 'keyup':
            key = KeySerializer.from_string(action.get('key_code', ''))
            if key:
                self.keyboard.release(key)
                if action.get('key_code', '') in self.pressed_keys:
                    self.pressed_keys.remove(action.get('key_code', ''))

    def _cleanup(self):
        for btn in list(self.pressed_buttons):
            try: self.mouse.release(self._get_button_object(btn))
            except: pass
        for k_str in list(self.pressed_keys):
            try: 
                k = KeySerializer.from_string(k_str)
                if k: self.keyboard.release(k)
            except: pass
        self.is_playing = False
        if self.listener: self.listener.stop()

    def stop(self):
        self.is_playing = False
        self.stop_key_pressed = True

class HistoryManager:
    def __init__(self, limit=HISTORY_LIMIT):
        self.history = []
        self.current_index = -1
        self.limit = limit
        self.locked = False

    def save_state(self, actions):
        if self.locked: return
        if self.current_index + 1 < len(self.history):
            self.history = self.history[:self.current_index + 1]
        self.history.append(copy.deepcopy(actions))
        if len(self.history) > self.limit: self.history.pop(0)
        self.current_index = len(self.history) - 1

    def undo(self):
        if self.current_index > 0:
            self.current_index -= 1
            return copy.deepcopy(self.history[self.current_index])
        return None

    def redo(self):
        if self.current_index < len(self.history) - 1:
            self.current_index += 1
            return copy.deepcopy(self.history[self.current_index])
        return None

class CSVHandler:
    FIELDS = ['type', 'x', 'y', 'button', 'key_code', 'delay_ms', 'loop_count', 'file_path', 'dx', 'dy', 'comment', 'is_bookmark', 'is_breakpoint']
    
    @staticmethod
    def save(path, actions):
        try:
            with open(path, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=CSVHandler.FIELDS)
                writer.writeheader()
                for a in actions:
                    writer.writerow({k: a.get(k, '') for k in CSVHandler.FIELDS})
            return True
        except Exception as e:
            messagebox.showerror("Error", str(e))
            return False

    @staticmethod
    def load(path):
        actions = []
        try:
            with open(path, 'r', newline='', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    actions.append({k: v for k, v in row.items() if v})
        except Exception as e:
            print(f"Load error: {e}")
        return actions

class EditDialog:
    def __init__(self, parent, action):
        self.dialog = tk.Toplevel(parent)
        self.dialog.title("Edit Action")
        self.dialog.geometry("460x520")
        self.dialog.transient(parent)
        self.dialog.grab_set()
        
        self.result = None
        self.action = action.copy() if action else {}
        self.widgets = {} 
        self.capturing = False 
        
        self._build_ui()
        
        self.dialog.bind("<Return>", lambda e: self._on_enter())
        self.dialog.bind("<Escape>", lambda e: self._on_escape())
        
        x = parent.winfo_rootx() + 50
        y = parent.winfo_rooty() + 50
        self.dialog.geometry(f"+{x}+{y}")
        
        if 'comment' in self.widgets:
            self.widgets['comment'].focus_set()
            self.widgets['comment'].select_range(0, tk.END)

    def _build_ui(self):
        frame = tk.Frame(self.dialog, padx=15, pady=15)
        frame.pack(fill=tk.BOTH, expand=True)

        types = ['move', 'mousedown', 'mouseup', 'click', 'keydown', 'keyup', 'pause', 'loop_start', 'loop_end', 'include', 'scroll']
        
        fields = [
            ("Type:", 'type', types),
            ("X:", 'x', None),
            ("Y:", 'y', None),
            ("Mouse Button:", 'button', ['', 'left', 'right', 'middle']),
            ("Key Code:", 'key_code', 'capture'), 
            ("Delay (ms):", 'delay_ms', None),
            ("Loops:", 'loop_count', None),
            ("File Path:", 'file_path', 'browse'),
            ("Comment:", 'comment', None)
        ]

        self.vars = {}
        r = 0
        for lbl, key, extra in fields:
            tk.Label(frame, text=lbl, anchor='w').grid(row=r, column=0, sticky='w', pady=5)
            var = tk.StringVar(value=self.action.get(key, ''))
            self.vars[key] = var
            
            if isinstance(extra, list):
                w = ttk.Combobox(frame, textvariable=var, values=extra, state='readonly')
                w.grid(row=r, column=1, sticky='ew')
            elif extra == 'browse':
                fr = tk.Frame(frame)
                fr.grid(row=r, column=1, sticky='ew')
                tk.Entry(fr, textvariable=var).pack(side=tk.LEFT, fill=tk.X, expand=True)
                tk.Button(fr, text="...", width=3, command=lambda v=var: self._browse(v)).pack(side=tk.RIGHT, padx=2)
            elif extra == 'capture':
                fr = tk.Frame(frame)
                fr.grid(row=r, column=1, sticky='ew')
                entry = tk.Entry(fr, textvariable=var)
                entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
                self.key_capture_btn = tk.Button(fr, text="Record Key", command=lambda v=var: self._start_key_capture(v))
                self.key_capture_btn.pack(side=tk.RIGHT, padx=2)
                self.widgets[key] = entry
            else:
                w = tk.Entry(frame, textvariable=var)
                w.grid(row=r, column=1, sticky='ew')
                self.widgets[key] = w
            r += 1
        frame.columnconfigure(1, weight=1)

        btn_f = tk.Frame(self.dialog, pady=10)
        btn_f.pack(side=tk.BOTTOM, fill=tk.X)
        
        tk.Button(btn_f, text="Save (Enter)", command=self._save, width=12, bg='#e1f5fe').pack(side=tk.RIGHT, padx=10)
        tk.Button(btn_f, text="Cancel (Esc)", command=self.dialog.destroy, width=12).pack(side=tk.RIGHT)

    def _browse(self, var):
        f = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if f: var.set(f)

    def _start_key_capture(self, var):
        self.capturing = True
        self.key_capture_btn.config(text="Press any key...", bg="yellow")
        self.key_capture_btn.focus_set() 
        self.key_capture_var = var
        self.key_listener = KeyboardListener(on_release=self._on_captured)
        self.key_listener.start()

    def _on_captured(self, key):
        key_str = KeySerializer.to_string(key)
        self.key_capture_var.set(key_str)
        self.key_listener.stop()
        self.dialog.after(0, lambda: self._end_capture())
        return False

    def _end_capture(self):
        self.capturing = False
        self.key_capture_btn.config(text="Record Key", bg="SystemButtonFace")

    def _on_enter(self):
        if self.capturing: return "break"
        self._save()

    def _on_escape(self):
        if self.capturing: return "break"
        self.dialog.destroy()

    def _save(self):
        for k, v in self.vars.items():
            val = v.get().strip()
            if val: self.action[k] = val
            elif k in self.action: del self.action[k]
        self.result = self.action
        self.dialog.destroy()

    def show(self):
        self.dialog.wait_window()
        return self.result

# --- MAIN APP ---

class MacroApp:
    def __init__(self, root):
        self.root = root
        self.root.title(WINDOW_TITLE)
        self.root.geometry(WINDOW_SIZE)

        self.actions = []
        self.clipboard = []
        self.current_file = None
        self.rec_queue = queue.Queue()
        self.last_rec_time = 0
        self.rec_counter = 0
        self.recording_insert_idx = None
        self.last_search_query = ""
        self.paused_state = False

        self.recorder = UnifiedRecorder(self.rec_queue)
        self.player = MacroPlayer()
        self.history = HistoryManager()
        self.recent = RecentFilesManager()

        self.history.save_state([])
        
        self._create_menu()
        self._setup_layout()
        self._setup_bindings()
        self._process_queue()

    def _create_menu(self):
        menubar = Menu(self.root)
        self.root.config(menu=menubar)

        # File
        file_menu = Menu(menubar, tearoff=0)
        file_menu.add_command(label="New", command=self.new_file, accelerator="Ctrl+N")
        file_menu.add_command(label="Open...", command=self.load_file, accelerator="Ctrl+O")
        file_menu.add_command(label="Save", command=self.save_file, accelerator="Ctrl+S")
        file_menu.add_separator()
        self.recent_menu = Menu(file_menu, tearoff=0)
        file_menu.add_cascade(label="Recent Files", menu=self.recent_menu)
        self._update_recent_menu()
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.root.quit)
        menubar.add_cascade(label="File", menu=file_menu)

        # Edit
        edit_menu = Menu(menubar, tearoff=0)
        edit_menu.add_command(label="Undo", command=self.undo, accelerator="Ctrl+Z")
        edit_menu.add_command(label="Redo", command=self.redo, accelerator="Ctrl+Y")
        edit_menu.add_separator()
        edit_menu.add_command(label="Cut", command=self.cut_action, accelerator="Ctrl+X")
        edit_menu.add_command(label="Copy", command=self.copy_action, accelerator="Ctrl+C")
        edit_menu.add_command(label="Paste", command=self.paste_action, accelerator="Ctrl+V")
        edit_menu.add_command(label="Delete", command=self.delete_action, accelerator="Del")
        edit_menu.add_separator()
        edit_menu.add_command(label="Toggle Bookmark", command=self.toggle_bookmark, accelerator="Ctrl+B")
        edit_menu.add_command(label="Toggle Breakpoint", command=self.toggle_breakpoint, accelerator="F9")
        edit_menu.add_separator()
        edit_menu.add_command(label="Find / Next", command=self.find_action, accelerator="F3")
        edit_menu.add_command(label="Select All", command=self.select_all, accelerator="Ctrl+A")
        menubar.add_cascade(label="Edit", menu=edit_menu)
        
        # Insert
        insert_menu = Menu(menubar, tearoff=0)
        insert_menu.add_command(label="Add Action...", command=self.add_manual_action, accelerator="Ins")
        insert_menu.add_separator()
        insert_menu.add_command(label="Loop", command=self.add_loop)
        insert_menu.add_command(label="Include File", command=self.add_include)
        insert_menu.add_command(label="Comment", command=self.add_comment)
        menubar.add_cascade(label="Insert", menu=insert_menu)

        # Help
        help_menu = Menu(menubar, tearoff=0)
        help_menu.add_command(label="About", command=lambda: messagebox.showinfo("About", WINDOW_TITLE))
        menubar.add_cascade(label="Help", menu=help_menu)

        # Context Menu
        self.context_menu = Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="▶ Play From Here", command=self.play_from_here)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Toggle Bookmark", command=self.toggle_bookmark)
        self.context_menu.add_command(label="Toggle Breakpoint", command=self.toggle_breakpoint)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Copy", command=self.copy_action)
        self.context_menu.add_command(label="Paste", command=self.paste_action)
        self.context_menu.add_command(label="Delete", command=self.delete_action)

    def _update_recent_menu(self):
        self.recent_menu.delete(0, tk.END)
        files = self.recent.get_files()
        if not files:
            self.recent_menu.add_command(label="(Empty)", state="disabled")
        else:
            for f in files:
                self.recent_menu.add_command(label=f, command=lambda p=f: self.load_file_direct(p))

    def _setup_layout(self):
        toolbar = tk.Frame(self.root, bd=1, relief=tk.RAISED)
        toolbar.pack(side=tk.TOP, fill=tk.X)
        self._create_toolbar(toolbar)

        self.status_var = tk.StringVar(value="Ready")
        self.status_bar = tk.Label(self.root, textvariable=self.status_var, 
                                   relief=tk.SUNKEN, anchor='w', padx=5, bg="#f0f0f0")
        self.status_bar.pack(side=tk.BOTTOM, fill=tk.X)

        tree_frame = tk.Frame(self.root)
        tree_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        cols = ('id', 'type', 'x', 'y', 'button', 'key_code', 'delay_ms', 'loop_count', 'file_path', 'comment')
        self.tree = ttk.Treeview(tree_frame, columns=cols, show='headings', selectmode='extended')
        
        headers = {'id': '#', 'type': 'Type', 'x': 'X', 'y': 'Y', 'button': 'Btn', 'key_code': 'Key',
                   'delay_ms': 'Delay', 'loop_count': 'Loops', 'file_path': 'File', 'comment': 'Comment'}
        widths = {'id': 40, 'type': 80, 'x': 50, 'y': 50, 'button': 60, 'key_code': 60,
                  'delay_ms': 60, 'loop_count': 50, 'file_path': 100, 'comment': 150}
        
        for col, txt in headers.items():
            self.tree.heading(col, text=txt)
            self.tree.column(col, width=widths[col])

        sb = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.tag_configure('pause', foreground='#666666')
        self.tree.tag_configure('include', foreground='#0000AA')
        self.tree.tag_configure('bold_action', font=('Segoe UI', 9, 'bold'))
        self.tree.tag_configure('key_action', foreground='#8B0000', font=('Segoe UI', 9, 'bold'))
        self.tree.tag_configure('loop', background='#F0F8FF')
        # New Tags
        self.tree.tag_configure('bookmark_row', background='#E0FFFF') # Cyan
        self.tree.tag_configure('breakpoint_row', foreground='white', background='#CD5C5C') # IndianRed

    def _create_toolbar(self, parent):
        def grp(txt):
            f = tk.LabelFrame(parent, text=txt, padx=5, pady=2)
            f.pack(side=tk.LEFT, padx=5, pady=5, fill=tk.Y)
            return f
        
        def btn(par, icon, cmd, tip, fg=None):
            b = tk.Button(par, text=icon, command=cmd, width=3, font=("Segoe UI Emoji", 11))
            if fg: b.config(fg=fg)
            b.pack(side=tk.LEFT, padx=1)
            ToolTip(b, tip)
            return b

        g_file = grp("File")
        btn(g_file, "📄", self.new_file, "New File")
        btn(g_file, "📂", self.load_file, "Open File")
        btn(g_file, "💾", self.save_file, "Save File")

        g_rec = grp("Macro")
        self.btn_rec = btn(g_rec, "🔴", self.toggle_record, "Record (F5)", fg='red')
        self.btn_play = btn(g_rec, "▶", self.play_macro, "Play/Continue (F8)", fg='green')
        btn(g_rec, "⏹", self.stop_all, "Stop/Reset (F6)")

        g_nav = grp("Bookmarks")
        btn(g_nav, "◀🔖", self.prev_bookmark, "Previous Bookmark")
        btn(g_nav, "🔖▶", self.next_bookmark, "Next Bookmark")

        g_edit = grp("Edit")
        btn(g_edit, "↶", self.undo, "Undo (Ctrl+Z)")
        btn(g_edit, "↷", self.redo, "Redo (Ctrl+Y)")
        tk.Frame(g_edit, width=5).pack(side=tk.LEFT)
        btn(g_edit, "⬆", self.move_up, "Move Up")
        btn(g_edit, "⬇", self.move_down, "Move Down")
        btn(g_edit, "❌", self.delete_action, "Delete")

        g_ins = grp("Insert")
        btn(g_ins, "🔄", self.add_loop, "Add Loop")
        btn(g_ins, "📁", self.add_include, "Include File")
        btn(g_ins, "💬", self.add_comment, "Add Comment")

    def _setup_bindings(self):
        self.root.bind("<Control-n>", lambda e: self.new_file())
        self.root.bind("<Control-o>", lambda e: self.load_file())
        self.root.bind("<Control-s>", lambda e: self.save_file())
        self.root.bind("<F5>", lambda e: self.toggle_record())
        self.root.bind("<F6>", lambda e: self.stop_all())
        self.root.bind("<F8>", lambda e: self.play_macro())
        self.root.bind("<Escape>", lambda e: self.stop_all())
        self.root.bind("<Control-z>", lambda e: self.undo())
        self.root.bind("<Control-y>", lambda e: self.redo())
        self.root.bind("<Delete>", lambda e: self.delete_action())
        self.root.bind("<Insert>", lambda e: self.add_manual_action())
        self.root.bind("<Control-c>", lambda e: self.copy_action())
        self.root.bind("<Control-v>", lambda e: self.paste_action())
        self.root.bind("<Control-x>", lambda e: self.cut_action())
        self.root.bind("<Control-a>", lambda e: self.select_all())
        self.root.bind("<F3>", lambda e: self.find_action()) 
        self.root.bind("<Control-f>", lambda e: self.find_action())
        self.root.bind("<Control-b>", lambda e: self.toggle_bookmark())
        self.root.bind("<F9>", lambda e: self.toggle_breakpoint())

        self.tree.bind("<Prior>", self.move_page_up)
        self.tree.bind("<Next>", self.move_page_down)
        self.tree.bind("<Double-1>", self.on_double_click)
        self.tree.bind("<Return>", self.on_double_click)
        self.tree.bind("<Button-3>", self.show_context_menu)

    # --- RECORDING ---

    def _process_queue(self):
        while not self.rec_queue.empty():
            try:
                ev = self.rec_queue.get_nowait()
                etype, *args = ev
                ts = args[-1]

                if self.last_rec_time > 0:
                    delta_sec = ts - self.last_rec_time
                    delta_ms = delta_sec * 1000.0
                    if delta_ms > 0:
                        self._add_action({'type': 'pause', 'delay_ms': f"{delta_ms:.4f}"})
                
                self.last_rec_time = ts
                
                act = {'type': etype}
                if etype in ['move', 'mousedown', 'mouseup']:
                    act.update({'x': args[0], 'y': args[1]})
                    if etype != 'move': act['button'] = args[2]
                elif etype in ['keydown', 'keyup']:
                    act.update({'key_code': args[0]})
                elif etype == 'scroll':
                    act.update({'x': args[0], 'y': args[1], 'dx': args[2], 'dy': args[3]})

                if etype == 'move' and self.actions:
                    target_idx = self.recording_insert_idx - 1 if self.recording_insert_idx else len(self.actions) - 1
                    if 0 <= target_idx < len(self.actions) and self.actions[target_idx].get('type') == 'move':
                        self.actions[target_idx] = act 
                    else:
                        self._add_action(act)
                else:
                    self._add_action(act)

                if etype != 'move' or len(self.actions) % 50 == 0:
                    self.refresh_table(scroll_to_active=True)

            except queue.Empty: break
        
        if self.recorder.is_recording:
            self.btn_rec.config(bg='#ffcccc', relief=tk.SUNKEN)
        else:
            self.btn_rec.config(bg='SystemButtonFace', relief=tk.RAISED)

        self.root.after(10, self._process_queue)

    def _add_action(self, action):
        if self.recording_insert_idx is not None:
            self.actions.insert(self.recording_insert_idx, action)
            self.recording_insert_idx += 1
        else:
            self.actions.append(action)

    def toggle_record(self):
        if self.recorder.is_recording:
            self.stop_all()
        else:
            self.save_history()
            self.rec_counter += 1
            
            sel = self.tree.selection()
            if sel:
                idx = self.tree.index(sel[-1]) + 1
                self.recording_insert_idx = idx
            else:
                self.recording_insert_idx = len(self.actions)

            self._add_action({'type': 'comment', 'comment': f'--- Start Rec [{self.rec_counter}] ---'})

            self.last_rec_time = time.perf_counter()
            self.recorder.start_recording()
            self.status_var.set("Recording... Press F6 to STOP")

    def stop_all(self):
        if self.recorder.is_recording:
            self.recorder.stop_recording()
            self._add_action({'type': 'comment', 'comment': f'--- End Rec [{self.rec_counter}] ---'})
            self.recording_insert_idx = None
            self.save_history()
            self.refresh_table(scroll_to_active=True)
            self.status_var.set("Recording Stopped")
        
        if self.player.is_playing or self.paused_state:
            self.player.stop()
            self.paused_state = False
            self.btn_play.config(text="▶", fg="green")
            self.status_var.set("Playback Stopped/Reset")

    def play_macro(self, start_actions=None):
        if not self.actions and not start_actions: return
        
        # Logic for "Continue" from Breakpoint
        if self.paused_state and not start_actions:
            self.paused_state = False
            self.btn_play.config(text="▶", fg="green")
            actions_to_play = self.player.remaining_actions
            resume = True
        else:
            # Fresh Start
            self.stop_all() # Reset any previous states
            actions_to_play = start_actions if start_actions else self.actions
            resume = False

        self.status_var.set("Playback Started...")
        
        def run_thread():
            self.player.play(
                actions_to_play, 
                status_callback=lambda m: self.status_var.set(m),
                on_breakpoint=self.on_breakpoint_hit,
                resume=resume
            )
            
        t = threading.Thread(target=run_thread, daemon=True)
        t.start()

    def on_breakpoint_hit(self, index):
        """Callback when player hits a breakpoint."""
        self.paused_state = True
        self.btn_play.config(text="▶ Continue", fg="blue")
        self.status_var.set(f"PAUSED at Breakpoint. Press F8/Play to Continue.")

    def play_from_here(self):
        sel = self.tree.selection()
        if not sel: return
        idx = self.tree.index(sel[0])
        # Slice list from index
        subset = self.actions[idx:]
        self.play_macro(start_actions=subset)

    # --- UI UPDATE ---

    def refresh_table(self, scroll_to_active=False):
        sel = self.tree.selection()
        saved_indices = [self.tree.index(i) for i in sel]
        
        self.tree.delete(*self.tree.get_children())
        
        for i, a in enumerate(self.actions):
            delay_disp = a.get('delay_ms','')
            if delay_disp:
                try: delay_disp = f"{float(delay_disp):.1f}"
                except: pass

            vals = (i+1, a.get('type',''), a.get('x',''), a.get('y',''), 
                    a.get('button',''), a.get('key_code', ''), 
                    delay_disp, a.get('loop_count',''), 
                    os.path.basename(a.get('file_path','')) if a.get('file_path') else '', 
                    a.get('comment',''))
            
            tag = []
            atype = a.get('type')
            if atype == 'pause': tag.append('pause')
            elif atype == 'include': tag.append('include')
            elif atype in ['mousedown','mouseup','click']: tag.append('bold_action')
            elif atype in ['keydown', 'keyup']: tag.append('key_action')
            elif atype in ['loop_start','loop_end']: tag.append('loop')
            
            # Feature tags
            if a.get('is_bookmark') == 'True': tag.append('bookmark_row')
            if a.get('is_breakpoint') == 'True': tag.append('breakpoint_row')
            
            self.tree.insert('', 'end', values=vals, tags=tuple(tag))

        children = self.tree.get_children()
        if saved_indices:
            try:
                to_select = [children[i] for i in saved_indices if i < len(children)]
                self.tree.selection_set(to_select)
            except: pass
        
        if scroll_to_active:
            if self.recording_insert_idx and self.recording_insert_idx < len(children):
                self.tree.see(children[self.recording_insert_idx])
            elif children:
                self.tree.see(children[-1])

    def show_context_menu(self, event):
        item = self.tree.identify_row(event.y)
        if item:
            self.tree.selection_set(item)
            self.context_menu.post(event.x_root, event.y_root)

    # --- FEATURES ---

    def toggle_bookmark(self):
        sel = self.tree.selection()
        if not sel: return
        self.save_history()
        for item in sel:
            idx = self.tree.index(item)
            curr = self.actions[idx].get('is_bookmark')
            self.actions[idx]['is_bookmark'] = 'False' if curr == 'True' else 'True'
        self.refresh_table()

    def toggle_breakpoint(self):
        sel = self.tree.selection()
        if not sel: return
        self.save_history()
        for item in sel:
            idx = self.tree.index(item)
            curr = self.actions[idx].get('is_breakpoint')
            self.actions[idx]['is_breakpoint'] = 'False' if curr == 'True' else 'True'
        self.refresh_table()

    def next_bookmark(self):
        children = self.tree.get_children()
        sel = self.tree.selection()
        start_idx = self.tree.index(sel[0]) + 1 if sel else 0
        
        # Search forward
        for i in range(start_idx, len(self.actions)):
            if self.actions[i].get('is_bookmark') == 'True':
                self.tree.selection_set(children[i])
                self.tree.see(children[i])
                return
        
        # Search from start
        for i in range(0, start_idx):
            if self.actions[i].get('is_bookmark') == 'True':
                self.tree.selection_set(children[i])
                self.tree.see(children[i])
                return

    def prev_bookmark(self):
        children = self.tree.get_children()
        sel = self.tree.selection()
        start_idx = self.tree.index(sel[0]) - 1 if sel else len(self.actions) - 1
        
        # Search backward
        for i in range(start_idx, -1, -1):
            if self.actions[i].get('is_bookmark') == 'True':
                self.tree.selection_set(children[i])
                self.tree.see(children[i])
                return
        
        # Search from end
        for i in range(len(self.actions)-1, start_idx, -1):
            if self.actions[i].get('is_bookmark') == 'True':
                self.tree.selection_set(children[i])
                self.tree.see(children[i])
                return

    def find_action(self):
        query = simpledialog.askstring("Find", "Search in comments:", 
                                     parent=self.root, 
                                     initialvalue=self.last_search_query)
        if not query: return
        self.last_search_query = query
        query = query.lower()
        
        children = self.tree.get_children()
        sel = self.tree.selection()
        
        start_idx = 0
        if sel:
            start_idx = self.tree.index(sel[0]) + 1
            if start_idx >= len(children): start_idx = 0
            
        found_idx = -1
        # Loop forward
        for i in range(start_idx, len(self.actions)):
            if query in str(self.actions[i].get('comment', '')).lower():
                found_idx = i
                break
        
        # Wrap around
        if found_idx == -1 and start_idx > 0:
             for i in range(0, start_idx):
                if query in str(self.actions[i].get('comment', '')).lower():
                    found_idx = i
                    break
        
        if found_idx != -1:
            item = children[found_idx]
            self.tree.selection_set(item)
            self.tree.see(item)
            self.tree.focus(item)
            self.status_var.set(f"Found at line {found_idx + 1}")
        else:
            messagebox.showinfo("Find", "Text not found.")

    # --- EDITING & NAVIGATION ---

    def on_double_click(self, event):
        if event.keysym == 'Return':
            sel = self.tree.selection()
            if not sel: return
            item = sel[0]
        else:
            item = self.tree.identify_row(event.y)
        
        if item:
            idx = self.tree.index(item)
            res = EditDialog(self.root, self.actions[idx]).show()
            if res:
                self.save_history()
                self.actions[idx] = res
                self.refresh_table()
                new_item = self.tree.get_children()[idx]
                self.tree.selection_set(new_item)
                self.tree.see(new_item)
                self.tree.focus(new_item)

    def add_manual_action(self):
        res = EditDialog(self.root, {'type': 'pause', 'delay_ms': '1000'}).show()
        if res:
            self.save_history()
            sel = self.tree.selection()
            idx = self.tree.index(sel[-1]) + 1 if sel else len(self.actions)
            self.actions.insert(idx, res)
            self.refresh_table()
            new_item = self.tree.get_children()[idx]
            self.tree.selection_set(new_item)
            self.tree.see(new_item)

    def add_loop(self):
        self.save_history()
        sel = self.tree.selection()
        indices = sorted([self.tree.index(i) for i in sel])
        count = simpledialog.askinteger("Loop", "Enter loop count:", parent=self.root, minvalue=1, initialvalue=5)
        if not count: return

        if indices:
            start_idx = indices[0]
            end_idx = indices[-1]
            self.actions.insert(start_idx, {'type': 'loop_start', 'loop_count': str(count), 'comment': f'Loop Start ({count}x)'})
            self.actions.insert(end_idx + 2, {'type': 'loop_end', 'comment': 'Loop End'})
        else:
            self.actions.append({'type': 'loop_start', 'loop_count': str(count), 'comment': f'Loop Start ({count}x)'})
            self.actions.append({'type': 'loop_end', 'comment': 'Loop End'})
        self.refresh_table()

    def add_include(self):
        path = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if path:
            self.save_history()
            sel = self.tree.selection()
            idx = self.tree.index(sel[-1]) + 1 if sel else len(self.actions)
            self.actions.insert(idx, {'type': 'include', 'file_path': path, 'comment': os.path.basename(path)})
            self.refresh_table()

    def add_comment(self):
        self.save_history()
        sel = self.tree.selection()
        idx = self.tree.index(sel[-1]) + 1 if sel else len(self.actions)
        self.actions.insert(idx, {'type': 'comment', 'comment': 'Comment'})
        self.refresh_table()

    def move_up(self):
        sel = self.tree.selection()
        if not sel: return
        self.save_history()
        indices = sorted([self.tree.index(i) for i in sel])
        if indices[0] == 0: return
        new_sel = []
        for i in indices:
            self.actions[i], self.actions[i-1] = self.actions[i-1], self.actions[i]
            new_sel.append(i-1)
        self.refresh_table()
        children = self.tree.get_children()
        self.tree.selection_set([children[i] for i in new_sel])
        self.tree.see(children[new_sel[0]])

    def move_down(self):
        sel = self.tree.selection()
        if not sel: return
        self.save_history()
        indices = sorted([self.tree.index(i) for i in sel])
        if indices[-1] == len(self.actions) - 1: return
        new_sel = []
        for i in reversed(indices):
            self.actions[i], self.actions[i+1] = self.actions[i+1], self.actions[i]
            new_sel.append(i+1)
        self.refresh_table()
        children = self.tree.get_children()
        self.tree.selection_set([children[i] for i in new_sel])
        self.tree.see(children[new_sel[-1]])

    def move_page_up(self, event):
        sel = self.tree.selection()
        if not sel: return "break"
        idx = self.tree.index(sel[0])
        new_idx = max(0, idx - 15)
        self.tree.selection_set(self.tree.get_children()[new_idx])
        self.tree.see(self.tree.get_children()[new_idx])
        return "break"

    def move_page_down(self, event):
        sel = self.tree.selection()
        if not sel: return "break"
        idx = self.tree.index(sel[-1])
        new_idx = min(len(self.actions) - 1, idx + 15)
        self.tree.selection_set(self.tree.get_children()[new_idx])
        self.tree.see(self.tree.get_children()[new_idx])
        return "break"

    def delete_action(self):
        sel = self.tree.selection()
        if not sel: return
        self.save_history()
        
        first_sel_idx = self.tree.index(sel[0])
        indices = sorted([self.tree.index(i) for i in sel], reverse=True)
        for i in indices: del self.actions[i]
        self.refresh_table()
        
        children = self.tree.get_children()
        if children:
            new_idx = min(first_sel_idx, len(children)-1)
            new_item = children[new_idx]
            self.tree.selection_set(new_item)
            self.tree.focus(new_item) 

    def copy_action(self):
        sel = self.tree.selection()
        if sel:
            self.clipboard = [copy.deepcopy(self.actions[self.tree.index(i)]) for i in sel]
            self.status_var.set(f"Copied {len(self.clipboard)} rows")

    def paste_action(self):
        if not self.clipboard: return
        self.save_history()
        sel = self.tree.selection()
        idx = self.tree.index(sel[-1]) + 1 if sel else len(self.actions)
        for a in self.clipboard:
            self.actions.insert(idx, copy.deepcopy(a))
            idx += 1
        self.refresh_table()

    def cut_action(self):
        self.copy_action()
        self.delete_action()

    def select_all(self):
        self.tree.selection_set(self.tree.get_children())

    def undo(self):
        s = self.history.undo()
        if s is not None:
            self.actions = s
            self.refresh_table()

    def redo(self):
        s = self.history.redo()
        if s is not None:
            self.actions = s
            self.refresh_table()

    def save_history(self):
        self.history.save_state(self.actions)

    # --- FILE OPS ---

    def new_file(self):
        if self.actions and not messagebox.askyesno("New", "Clear current actions?"): return
        self.actions = []
        self.current_file = None
        self.history.save_state([])
        self.refresh_table()
        self.root.title(f"{WINDOW_TITLE} - New File")

    def load_file(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv")])
        if p: self.load_file_direct(p)

    def load_file_direct(self, path):
        if os.path.exists(path):
            self.actions = CSVHandler.load(path)
            self.current_file = path
            self.recent.add_file(path)
            self._update_recent_menu()
            self.history = HistoryManager()
            self.history.save_state(self.actions)
            self.refresh_table()
            self.root.title(f"{WINDOW_TITLE} - {os.path.basename(path)}")
        else:
            messagebox.showerror("Error", "File not found")

    def save_file(self):
        if not self.actions: return
        if not self.current_file:
            self.current_file = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if self.current_file:
            if CSVHandler.save(self.current_file, self.actions):
                self.recent.add_file(self.current_file)
                self._update_recent_menu()
                self.root.title(f"{WINDOW_TITLE} - {os.path.basename(self.current_file)}")
                self.status_var.set("Saved")

if __name__ == "__main__":
    root = tk.Tk()
    app = MacroApp(root)
    root.mainloop()