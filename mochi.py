"""Mochi, a tiny desktop friend for Windows. For voice: py -m pip install SpeechRecognition pyaudio edge-tts"""
import ctypes, json, math, os, random, re, shutil, tempfile, subprocess, sys, threading, time, urllib.request, webbrowser
import tkinter as tk
from ctypes import wintypes
from tkinter import messagebox, simpledialog
from urllib.parse import quote_plus
import queue
try:
    import speech_recognition as sr
except ImportError:
    sr = None
AI_KEY = os.environ.get("ANTHROPIC_API_KEY")     # optional, for free conversation

if sys.platform != "win32":
    sys.exit("Mochi runs on Windows only.")

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
user32.SetProcessDPIAware()
user32.GetForegroundWindow.restype = wintypes.HWND
kernel32.GetTickCount.restype = wintypes.DWORD

W, H, KEY = 200, 190, "#ff00fe"          # KEY is the see-through colour
SKIN, LINE, PINK = "#ffe0cc", "#5b4038", "#ff9fb0"
HAIR, DRESS = "#7a4a3a", "#b9a7ff"
# Uses the voice built into Windows, preferring a female one.
SPEAK = ("Add-Type -AssemblyName System.Speech;"
         "$v=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
         "$v.SelectVoiceByHints('Female');$v.Rate=0;$v.Volume=100;"
         "$v.Speak([Console]::In.ReadToEnd())")
CHATTER = ("Have you had some water today?", "I like keeping you company.",
           "Stretch your shoulders with me!", "What are you working on?",
           "You're doing well. Keep going!")
TALK = (  # (words to listen for, possible answers)
    (("how are you",), ("I'm happy now that you're here!", "Pretty good! How are you?")),
    (("your name", "who are you"), ("I'm Mochi, your desktop friend.",)),
    (("sad", "tired", "stress", "bad day", "lonely"), ("I'm sorry it's heavy right now. Want to tell me about it?",)),
    (("love you", "cute", "pretty"), ("Aww, you're making me blush!",)),
    (("joke",), ("Why did the computer get cold? It left its Windows open!",)),
    (("thank",), ("You're welcome!",)),
    (("bye", "good night"), ("Bye bye! Come back soon.",)),
    (("hello", "hi", "hey", "namaste"), ("Hello! Nice to hear from you.", "Hi hi! What's up?")),
)
UNDO = os.path.join(os.path.expanduser("~"), ".mochi_undo.json")


class LASTINPUT(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds():
    info = LASTINPUT(ctypes.sizeof(LASTINPUT), 0)
    user32.GetLastInputInfo(ctypes.byref(info))
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000


def work_area():
    r = wintypes.RECT()
    user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)   # screen minus taskbar
    return r


def active_window():
    """(title, rect) of the window in use, or None for Mochi herself and the desktop."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    cls, title, rect = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(256), wintypes.RECT()
    user32.GetClassNameW(hwnd, cls, 64)
    if pid.value == os.getpid() or cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
        return None
    user32.GetWindowTextW(hwnd, title, 256)
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return title.value.lower(), rect


def desktop_path():
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0, None, 0, buf)   # works with OneDrive too
    return buf.value


class Pet:
    def __init__(self):
        self.root = root = tk.Tk()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", KEY)
        self.c = tk.Canvas(root, width=W, height=H, bg=KEY, highlightthickness=0)
        self.c.pack()
        area = work_area()
        self.x, self.y = area.right - W - 40, area.bottom - H
        self.vx = self.vy = 0.0
        self.drag = None
        self.mood, self.until, self.text = None, 0, ""
        self.walk, self.next_choice = 0, 0
        self.window, self.pokes, self.shakes, self.t = None, [], [], 0
        self.voice, self.muted, self.next_chat = None, False, time.time() + 300
        self.heard, self.listening, self.history = queue.Queue(), sr is not None, []
        self.c.bind("<ButtonPress-1>", self.press)
        self.c.bind("<B1-Motion>", self.move)
        self.c.bind("<ButtonRelease-1>", self.release)
        self.c.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        self.c.bind("<Double-Button-1>", lambda e: self.ask())
        self.menu = m = tk.Menu(root, tearoff=0)
        for label, cmd in (("Talk to me...", self.ask), ("Voice on / off", self.mute), ("Microphone on / off", self.toggle_mic), ("Play a game", lambda: self.feel("play", 20, "Player two is ready!")),
                           ("Celebrate a win", lambda: self.feel("happy", 4, "We won!!")),
                           ("Nap", lambda: self.feel("sleep", 60)), ("Tidy my desktop", self.tidy),
                           ("Undo tidy", self.undo), ("Quit", root.destroy)):
            m.add_command(label=label, command=cmd)
        self.feel("happy", 4, "Hi! Right-click me.")
        if sr:
            threading.Thread(target=self.listen, daemon=True).start()
        else:
            self.feel("pout", 8, "I can't hear yet. Please install the voice packages.")
        self.setup()
        self.tick()
        root.mainloop()

    def speaking(self):
        return self.voice is not None and self.voice.poll() is None

    def toggle_mic(self):
        if not sr:
            return self.feel("pout", 6, "Voice packages are not installed.")
        self.listening = not self.listening
        self.feel("idle", 3, "I'm listening." if self.listening else "Microphone off.")

    def listen(self):
        """Runs in the background; passes what it hears to the main loop."""
        ears = sr.Recognizer()
        try:
            with sr.Microphone() as mic:
                ears.adjust_for_ambient_noise(mic, duration=1)
                while True:
                    if not self.listening or self.speaking():     # don't hear herself
                        time.sleep(0.2)
                        continue
                    try:
                        audio = ears.listen(mic, timeout=3, phrase_time_limit=10)
                        if self.listening and not self.speaking():
                            self.heard.put(ears.recognize_google(audio, language="en-IN"))
                    except (sr.WaitTimeoutError, sr.UnknownValueError):
                        pass
                    except sr.RequestError:
                        self.heard.put(None)
                        time.sleep(10)
        except (OSError, AttributeError):
            self.listening = False
            self.heard.put(False)

    def think(self, q):
        """Ask the AI service in the background."""
        self.history = self.history[-10:] + [{"role": "user", "content": q}]
        body = {"model": "claude-haiku-5-5", "max_tokens": 200, "messages": self.history[:],
                "system": "You are Mochi, a cheerful, kind desktop companion. Reply in one or two short "
                          "spoken sentences, without emoji. If someone may be in danger, gently urge them "
                          "to contact emergency services or someone they trust."}
        while body["messages"][0]["role"] != "user":
            body["messages"].pop(0)

        def work():
            try:
                req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(),
                    {"x-api-key": AI_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"})
                with urllib.request.urlopen(req, timeout=30) as res:
                    data = json.load(res)
                answer = " ".join(b["text"] for b in data["content"] if b["type"] == "text")
                self.history.append({"role": "assistant", "content": answer})
                self.heard.put(("say", answer))
            except Exception as err:
                print(err)
                self.heard.put(("say", "I couldn't reach my thinking service."))

        threading.Thread(target=work, daemon=True).start()
        self.feel("idle", 30)

    def feel(self, mood, seconds, text=""):
        self.mood, self.until, self.text = mood, time.time() + seconds, text
        if text:
            self.say(text)

    def say(self, text):
        self.stop_voice()
        if not self.muted:
            me = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
            self.voice = subprocess.Popen(me + ["--say"],
                                          stdin=subprocess.PIPE, creationflags=0x08000000)
            self.voice.stdin.write(text.encode("utf-8"))
            self.voice.stdin.close()

    def stop_voice(self):
        if self.voice and self.voice.poll() is None:
            self.voice.kill()

    def mute(self):
        self.muted = not self.muted
        self.stop_voice()

    # mouse: drag, toss, poke, shake
    def press(self, e):
        self.drag = (e.x, e.y)
        self.trail = [(e.x_root, e.y_root)]
        self.shakes, self.mood = [], None

    def move(self, e):
        self.x, self.y = e.x_root - self.drag[0], e.y_root - self.drag[1]
        dx = e.x_root - self.trail[-1][0]
        if abs(dx) > 15 and (not self.shakes or (dx > 0) != self.shakes[-1]):
            self.shakes.append(dx > 0)
        self.trail = (self.trail + [(e.x_root, e.y_root)])[-5:]

    def release(self, e):
        first, last = self.trail[0], self.trail[-1]
        self.drag = None
        if len(self.trail) == 1:
            now = time.time()
            self.pokes = [p for p in self.pokes if now - p < 4] + [now]
            if len(self.pokes) >= 5:
                self.feel("pout", 4, "Hmph! Stop teasing.")
            else:
                self.feel("blush", 2, "Hehe...")
            return
        self.vx = max(-40, min(40, (last[0] - first[0]) / 3))
        self.vy = max(-40, min(40, (last[1] - first[1]) / 3))
        if len(self.shakes) > 5:
            self.feel("dizzy", 4, "So dizzy...")

    def physics(self):
        area = work_area()
        floor = area.bottom - H
        win = self.window[1] if self.window else None
        if win and win.top > H and win.left < self.x + W / 2 < win.right:
            ledge = win.top - H + 4
            if self.y <= ledge + 6:          # only land if she is above the window
                floor = min(floor, ledge)
        self.vy += 2
        self.x += self.vx
        self.y += self.vy
        if self.y >= floor:
            self.y, self.vy, self.vx = floor, 0, 0
            if time.time() > self.next_choice:
                self.walk = random.choice((-2, 0, 0, 2))
                self.next_choice = time.time() + random.uniform(2, 6)
            if not self.mood:
                self.x += self.walk
        if not area.left - 40 < self.x < area.right - W + 40:
            self.x = max(area.left - 40, min(self.x, area.right - W + 40))
            self.vx, self.walk = -self.vx * 0.6, -self.walk

    def current_mood(self):
        if self.drag:
            return "toss"
        if self.mood and time.time() < self.until:
            return self.mood
        self.mood, self.text = None, ""
        if idle_seconds() > 120:
            return "sleep"
        title = self.window[0] if self.window else ""
        if "instagram" in title:
            return "phone"
        if any(k in title for k in ("youtube", "spotify", "music", "vlc", "media player")):
            return "dance"
        return "idle"

    def draw(self, mood):
        c, t = self.c, self.t
        c.delete("all")
        sway = math.sin(t / 3) * 8 if mood == "dance" else 0
        bob = abs(math.sin(t / 4)) * 8 if mood in ("dance", "happy") else math.sin(t / 10) * 2
        x, y = 100 + sway, 100 - bob

        def line(*p, color=LINE, width=3, **kw):
            c.create_line(*p, fill=color, width=width, capstyle="round", **kw)

        def oval(cx, cy, rx, ry, fill, outline=LINE):
            c.create_oval(cx - rx, cy - ry, cx + rx, cy + ry, fill=fill, outline=outline, width=2)

        def shape(*p, fill):
            c.create_polygon(*p, fill=fill, outline=LINE, width=2)

        oval(x, y, 49, 48, HAIR)                                            # back hair
        for s in (-1, 1):
            oval(x + s * 40, y + 30, 13, 30, HAIR)
            line(x + s * 9, y + 60, x + s * 11, 178, color=SKIN, width=9)   # legs
            oval(x + s * 13, 180, 10, 6, PINK)                              # shoes
        shape(x - 16, y + 36, x + 16, y + 36, x + 30, y + 70, x - 30, y + 70, fill=DRESS)
        up = mood in ("toss", "happy")
        for s in (-1, 1):
            hx, hy = x + s * 36, y + (24 if up else 62)
            line(x + s * 17, y + 42, hx, hy, color=SKIN, width=9)
            oval(hx, hy, 6, 6, SKIN)
        oval(x, y + 4, 39, 36, SKIN)                                        # face
        shape(x - 42, y + 2, x - 40, y - 30, x, y - 47, x + 40, y - 30, x + 42, y + 2,
              x + 28, y - 17, x + 10, y - 10, x + 6, y - 24, x - 16, y - 12, x - 34, y - 14, fill=HAIR)
        for s in (-1, 1):                                                   # hair bow
            shape(x + 26, y - 36, x + 26 + s * 16, y - 46, x + 26 + s * 16, y - 26, fill=PINK)
        oval(x + 26, y - 36, 5, 5, PINK)
        for s in (-1, 1):
            ex, ey = x + s * 17, y + 5
            if mood == "sleep" or (mood == "idle" and t % 90 < 4):
                line(ex - 7, ey, ex + 7, ey)
            elif mood == "dizzy":
                line(ex - 5, ey - 5, ex + 5, ey + 5)
                line(ex - 5, ey + 5, ex + 5, ey - 5)
            elif mood in ("happy", "blush", "dance"):
                line(ex - 7, ey + 3, ex, ey - 4, ex + 7, ey + 3)
            else:
                oval(ex, ey, 7, 9, LINE)
                oval(ex - 2, ey - 3, 2, 3, "white", "white")
                line(ex + s * 5, ey - 6, ex + s * 11, ey - 10, width=2)     # lashes
                if mood == "pout":
                    line(ex - s * 9, ey - 16, ex + s * 7, ey - 11)
            oval(x + s * 27, y + 19, 9 if mood in ("blush", "pout") else 6, 4, PINK, PINK)
        talking = self.voice is not None and self.voice.poll() is None
        if talking and t % 8 < 4:
            oval(x, y + 26, 6, 6, "#c4485f")
        elif mood == "pout":
            line(x - 6, y + 29, x, y + 24, x + 6, y + 29)
        elif mood in ("toss", "dizzy"):
            oval(x, y + 27, 4, 5, "#c4485f")
        else:
            line(x - 7, y + 24, x, y + 29, x + 7, y + 24, smooth=True)
        if mood == "phone":
            c.create_rectangle(x - 11, y + 44, x + 11, y + 76, fill="#8ec5ff", outline=LINE, width=2)
        if mood == "play":
            c.create_rectangle(x - 28, y + 50, x + 28, y + 70, fill="#8ec5ff", outline=LINE, width=2)
            line(x - 20, y + 60, x - 10, y + 60)
            line(x - 15, y + 55, x - 15, y + 65)
            oval(x + 15, y + 60, 4, 4, PINK)
        if mood == "dance":
            c.create_arc(x - 50, y - 52, x + 50, y + 34, start=0, extent=180, style="arc", outline=PINK, width=6)
            for s in (-1, 1):
                oval(x + s * 48, y - 8, 8, 14, PINK)
        if self.listening:
            oval(188, 178, 5, 5, "#5fd38a")
        text = "z Z z" if mood == "sleep" else self.text
        if text:
            label = c.create_text(100, 28, text=text, width=178, fill=LINE, font=("Segoe UI", 9, "bold"))
            a, b, d, e = c.bbox(label)
            c.create_rectangle(a - 6, b - 4, d + 6, e + 4, fill="white", outline=PINK, width=2)
            c.tag_raise(label)

    def tick(self):
        self.t += 1
        self.window = active_window() or self.window if user32.GetForegroundWindow() else None
        if not self.drag:
            self.physics()
        if not self.heard.empty() and not self.speaking():
            got = self.heard.get()
            if got is None:
                self.feel("pout", 4, "I need the internet to hear you.")
            elif got is False:
                self.feel("pout", 5, "I can't find your microphone.")
            elif isinstance(got, tuple):
                self.feel("happy", max(5, len(got[1]) // 12), got[1])
            else:
                self.hear(got.strip())
        if time.time() > self.next_chat:
            self.next_chat = time.time() + random.uniform(600, 1200)
            if not self.mood and idle_seconds() < 120:
                self.feel("happy", 5, random.choice(CHATTER))
        self.root.geometry(f"{W}x{H}+{int(self.x)}+{int(self.y)}")
        self.draw(self.current_mood())
        self.root.after(33, self.tick)

    # helpers
    def ask(self):
        q = (simpledialog.askstring("Mochi", "Say something, or try: open notepad, search cute cats", parent=self.root) or "").strip()
        self.handle(q)

    def handle(self, q):
        if not q:
            return
        low = q.lower()
        apps = {"notepad": "notepad", "calculator": "calc", "paint": "mspaint", "files": "explorer",
                "settings": "ms-settings:", "youtube": "https://youtube.com",
                "instagram": "https://instagram.com", "whatsapp": "https://web.whatsapp.com"}
        if low.startswith("search "):
            webbrowser.open("https://www.google.com/search?q=" + quote_plus(q[7:]))
        elif low.startswith("open ") and low[5:] in apps:
            os.startfile(apps[low[5:]])
        elif "time" in low.split() or "time?" in low.split():
            return self.feel("happy", 4, "It's " + time.strftime("%I:%M %p"))
        else:
            words = " " + "".join(ch if ch.isalnum() else " " for ch in low) + " "
            for keys, answers in TALK:
                if any(" " + k in words and (len(k) > 3 or f" {k} " in words) for k in keys):
                    mood = "blush" if "cute" in keys else "idle"
                    return self.feel(mood, 6, random.choice(answers))
            if AI_KEY:
                return self.think(q)
            return self.feel("idle", 5, "Hmm, I don't know how to answer that yet.")
        self.feel("happy", 3, "On it!")

    def tidy(self):
        desk = desktop_path()
        files = [f for f in os.scandir(desk) if f.is_file()
                 and not f.name.lower().endswith((".lnk", ".url", ".ini"))
                 and not f.stat().st_file_attributes & 6]          # skip hidden/system
        if not files:
            return self.feel("happy", 3, "Already tidy!")
        if not messagebox.askyesno("Mochi", f"Move {len(files)} files into a 'Tidy' folder on your desktop?"):
            return
        dest = os.path.join(desk, "Tidy " + time.strftime("%Y-%m-%d %H%M%S"))
        os.makedirs(dest)
        moved = []
        for f in files:
            try:
                new = shutil.move(f.path, os.path.join(dest, f.name))
                moved.append((new, f.path))
            except OSError:
                pass
        with open(UNDO, "w", encoding="utf-8") as out:
            json.dump(moved, out)
        self.feel("happy", 4, f"Moved {len(moved)} files.")

    def undo(self):
        if not os.path.exists(UNDO):
            return self.feel("idle", 3, "Nothing to undo.")
        with open(UNDO, encoding="utf-8") as f:
            moved = json.load(f)
        left = []
        for new, old in moved:
            try:
                if os.path.exists(old):
                    raise OSError("a file with that name is already there")
                shutil.move(new, old)
            except OSError:
                left.append((new, old))
        if left:
            with open(UNDO, "w", encoding="utf-8") as out:
                json.dump(left, out)
        else:
            os.remove(UNDO)
        self.feel("happy", 4, f"Put back {len(moved) - len(left)} files.")


DATA = os.path.join(os.path.expanduser("~"), ".mochi.json")
WAKE = re.compile(r"\b(hey |hi )?(mochi|mochy|muchi|mochee|moti)\b")
OUTFITS = ("#b9a7ff", "#ff9fb0", "#8fd8c0", "#ffd166", "#7fb2ff")


HELP = """Say or type:
hello / how are you / tell me a joke
what's the time / what's the date / battery
open chrome (or any installed app, gmail, maps, downloads)
play <song> / search <words> / who is <name>
volume up / volume down / mute
take a screenshot / show desktop / lock my pc
remind me to <task> in <number> minutes
add <task> to my list / read my list / done <task>
focus / stop focus
my name is <name> / what's my name
weather in <city>
5 plus 3 / flip a coin / roll dice / motivate me
dance / snack / test voice / help"""


class Buddy(Pet):
    """Reminders, memory, commands and personality on top of the basic pet."""

    def setup(self):
        global DRESS
        try:
            with open(DATA, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}
        d = self.data
        for k, v in (("facts", {}), ("todo", []), ("reminders", []), ("outfit", 0), ("wake_word", False)):
            d.setdefault(k, v)
        DRESS = OUTFITS[d["outfit"] % len(OUTFITS)]
        self.awake_until, self.focus, self.last_talk = 0, None, time.time()
        for label, cmd in (("Wake word on / off", self.toggle_wake), ("Change outfit", self.outfit),
                           ("Give a snack", lambda: self.handle("snack")),
                           ("Start / stop focus timer", lambda: self.handle("stop focus" if self.focus else "focus")),
                           ("Start with Windows on / off", self.startup),
                           ("All commands", lambda: self.handle("help"))):
            self.menu.insert_command(0, label=label, command=cmd)
        today, name = time.strftime("%Y-%m-%d"), d["facts"].get("name", "")
        if d.get("greeted") != today:
            d["greeted"] = today
            hour = time.localtime().tm_hour
            part = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
            text = f"Good {part} {name}! You have {len(d['todo'])} things on your list."
            day = f"{time.localtime().tm_mday} {time.strftime('%B').lower()}"
            if re.search(rf"\b{day}\b", d["facts"].get("birthday", "")):
                text = f"Happy birthday {name}!"
            self.feel("happy", 7, text)
            self.save()

    def save(self):
        with open(DATA, "w", encoding="utf-8") as f:
            json.dump(self.data, f)

    def toggle_wake(self):
        self.data["wake_word"] = not self.data["wake_word"]
        self.save()
        self.feel("idle", 4, "Say my name first." if self.data["wake_word"] else "I'll answer everything I hear.")

    def outfit(self):
        global DRESS
        self.data["outfit"] += 1
        DRESS = OUTFITS[self.data["outfit"] % len(OUTFITS)]
        self.save()
        self.feel("happy", 3, "How do I look?")

    def startup(self):
        bat = os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs\Startup\mochi.bat")
        if os.path.exists(bat):
            os.remove(bat)
            return self.feel("idle", 4, "I won't start with Windows now.")
        run = f'"{sys.executable}"'
        if not getattr(sys, "frozen", False):
            run = f'"{sys.executable.replace("python.exe", "pythonw.exe")}" "{os.path.abspath(__file__)}"'
        with open(bat, "w", encoding="mbcs") as f:
            f.write(f'@start "" {run}\n')
        self.feel("happy", 4, "I'll be here when you switch on.")

    def hear(self, q):
        """Speech from the microphone: wait for the wake word."""
        low = q.lower()
        if self.data["wake_word"] and time.time() > self.awake_until and not WAKE.search(low):
            return
        self.awake_until = time.time() + 25          # follow-ups need no wake word
        rest = WAKE.sub("", low).strip()
        if rest:
            self.handle(rest)
        else:
            self.feel("happy", 3, "Yes?")

    def weather(self, city):
        def work():
            try:
                url = f"https://wttr.in/{quote_plus(city)}?format=%C,+%t"
                with urllib.request.urlopen(url, timeout=15) as res:
                    self.heard.put(("say", f"{city.title()}: {res.read().decode().strip()}"))
            except OSError:
                self.heard.put(("say", "I couldn't get the weather."))

        threading.Thread(target=work, daemon=True).start()

    def keys(self, *codes):
        for c in codes:
            user32.keybd_event(c, 0, 0, 0)
        for c in reversed(codes):
            user32.keybd_event(c, 0, 2, 0)

    def handle(self, q):
        if not q:
            return
        low, d = q.lower().strip(" .?!"), self.data
        facts, self.last_talk = d["facts"], time.time()
        say = lambda text, mood="happy": self.feel(mood, 6, text)
        timer = re.search(r"(\d+)\s*(second|minute|hour)", low)
        if timer and ("remind" in low or "timer" in low):
            secs = int(timer[1]) * {"second": 1, "minute": 60, "hour": 3600}[timer[2]]
            task = re.search(r"\bto (.+?)(?= in \d| after \d|$)", low)
            d["reminders"].append([time.time() + secs, task[1] if task else "your timer is done"])
            say(f"Okay, in {timer[1]} {timer[2]}s.")
        elif m := re.match(r"my (name|birthday|city|favou?rite .+?) is (.+)", low):
            facts[m[1]] = m[2]
            say(f"I'll remember your {m[1]}.")
        elif m := re.match(r"(?:what is|what's) my (.+)", low):
            say(f"Your {m[1]} is {facts[m[1]]}." if m[1] in facts else "You haven't told me yet.")
        elif m := re.match(r"add (.+?) to (?:my |the )?(?:list|to.?do.*)", low):
            d["todo"].append(m[1])
            say("Added.")
        elif m := re.match(r"(?:done|remove) (.+?)(?: from .*)?$", low):
            left = [t for t in d["todo"] if m[1] not in t]
            say("Ticked off!" if len(left) < len(d["todo"]) else "I can't find that one.")
            d["todo"] = left
        elif "my list" in low:
            say(", ".join(d["todo"]) or "Your list is empty.")
        elif "stop focus" in low:
            self.focus = None
            say("Focus timer stopped.")
        elif "focus" in low:
            self.focus = ["work", time.time() + 25 * 60]
            say("Focus for 25 minutes. You can do it!")
        elif "weather" in low:
            city = low.split(" in ")[-1] if " in " in low else facts.get("city")
            if city:
                self.weather(city)
            else:
                say("Tell me: my city is, and then the name.")
        elif low.startswith("play ") and "game" not in low:
            webbrowser.open("https://www.youtube.com/results?search_query=" + quote_plus(low[5:]))
            say("Here you go. Pick one!", "dance")
        elif "volume up" in low or "volume down" in low:
            for _ in range(5):
                self.keys(0xAF if "up" in low else 0xAE)
            say("Volume changed.")
        elif low in ("mute", "unmute"):
            self.keys(0xAD)
            say("Sound switched.")
        elif "screenshot" in low:
            self.keys(0x5B, 0x2C)
            say("Saved in Pictures, Screenshots.")
        elif low in ("lock", "lock my pc", "lock the pc", "lock computer"):
            say("Locking your PC.")
            self.root.after(2500, user32.LockWorkStation)
        elif "snack" in low or "feed" in low:
            say(random.choice(("Yum! Thank you!", "Mmm, mochi for Mochi!")), "blush")
        elif "dance" in low:
            self.feel("dance", 10, "Watch me!")
        elif low in ("help", "commands", "what can you do"):
            messagebox.showinfo("Mochi commands", HELP)
        elif "test voice" in low:
            say("Testing. Can you hear me clearly?")
        elif m := re.search(r"(\d+(?:\.\d+)?) ?(plus|\+|minus|-|times|into|x|\*|divided by|/) ?(\d+(?:\.\d+)?)", low):
            a, op, b = float(m[1]), m[2], float(m[3])
            if op in ("divided by", "/"):
                say(f"That's {a / b:g}." if b else "I can't divide by zero.")
            else:
                r = a + b if op in ("plus", "+") else a - b if op in ("minus", "-") else a * b
                say(f"That's {r:g}.")
        elif "date" in low.split() or "what day" in low:
            say(time.strftime("It's %A, %d %B %Y."))
        elif "battery" in low:
            power = (ctypes.c_ubyte * 12)()
            kernel32.GetSystemPowerStatus(power)
            say(f"Battery is at {power[2]} percent." if power[2] <= 100 else "I don't see a battery.")
        elif "coin" in low:
            say(random.choice(("Heads!", "Tails!")))
        elif "dice" in low:
            say(f"You rolled {random.randint(1, 6)}.")
        elif "motivat" in low:
            say(random.choice(("One small step still counts.", "Start for five minutes. I'm with you.")))
        elif "minimize" in low or "show desktop" in low:
            self.keys(0x5B, 0x44)
            say("Showing your desktop.")
        elif low.startswith("open "):
            self.open_thing(low[5:].strip())
        elif low.startswith(("who ", "what is ", "how to ", "where ", "why ")) and not AI_KEY:
            webbrowser.open("https://www.google.com/search?q=" + quote_plus(low))
            say("I looked it up for you.")
        else:
            return super().handle(q)
        self.save()

    def open_thing(self, name):
        sites = {"gmail": "https://mail.google.com", "google": "https://google.com",
                 "maps": "https://maps.google.com", "news": "https://news.google.com",
                 "youtube": "https://youtube.com", "instagram": "https://instagram.com",
                 "whatsapp": "https://web.whatsapp.com"}
        apps = {"notepad": "notepad", "calculator": "calc", "paint": "mspaint", "files": "explorer",
                "settings": "ms-settings:", "camera": "microsoft.windows.camera:",
                "downloads": os.path.expanduser("~/Downloads"), "desktop": desktop_path(),
                "documents": os.path.expanduser("~/Documents")}
        target = sites.get(name) or apps.get(name)
        if not target:            # any installed app with a Start menu shortcut
            for base in (os.environ["APPDATA"], os.environ["PROGRAMDATA"]):
                for folder, _, files in os.walk(os.path.join(base, r"Microsoft\Windows\Start Menu")):
                    for f in files:
                        if f.lower().endswith(".lnk") and name in f.lower() and "uninstall" not in f.lower():
                            target = target or os.path.join(folder, f)
        if not target:
            return self.feel("pout", 5, f"I can't find {name} on this PC.")
        os.startfile(target)
        self.feel("happy", 3, f"Opening {name}.")

    def tick(self):
        now = time.time()
        if not self.drag and not self.speaking():
            due = [r for r in self.data["reminders"] if r[0] <= now]
            if due:
                self.data["reminders"].remove(due[0])
                self.save()
                self.feel("happy", 8, "Reminder: " + due[0][1])
            elif self.focus and now > self.focus[1]:
                if self.focus[0] == "work":
                    self.focus = ["break", now + 300]
                    self.feel("happy", 8, "Break time! Stretch for five minutes.")
                else:
                    self.focus = None
                    self.feel("happy", 6, "Break's over. Say focus to go again.")
            elif now - self.last_talk > 3600 and idle_seconds() < 60:
                self.last_talk = now
                self.feel("pout", 5, "You haven't talked to me in an hour.")
        super().tick()


def speak_child():
    """Separate process: natural Indian voice, with the Windows voice as backup."""
    text = sys.stdin.buffer.read().decode("utf-8")
    path = os.path.join(tempfile.gettempdir(), f"mochi{os.getpid()}.mp3")
    try:
        import edge_tts
        edge_tts.Communicate(text, "hi-IN-SwaraNeural").save_sync(path)
        mci = ctypes.windll.winmm.mciSendStringW
        for cmd in (f'open "{path}" type mpegvideo alias m', "setaudio m volume to 1000",
                    "play m wait", "close m"):
            if mci(cmd, None, 0, None) and not cmd.startswith("setaudio"):
                raise OSError("could not play " + cmd)
        os.remove(path)
    except Exception:
        subprocess.run(["powershell", "-NoProfile", "-Command", SPEAK],
                       input=text.encode("ascii", "ignore"), creationflags=0x08000000)


if __name__ == "__main__":
    speak_child() if "--say" in sys.argv else Buddy()