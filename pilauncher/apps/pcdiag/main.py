"""Diagnostica PC: collegato a un PC Windows con la USB-C, il gadget fa da tastiera + chiavetta.

1. Il Pi scrive diag.ps1 nella sua chiavetta (immagine FAT16 con etichetta PIDIAG).
2. Quando il PC ha riconosciuto il gadget preme Win+R e digita un comando breve che trova la chiavetta e avvia lo
   script in PowerShell (utente normale, niente amministratore).
3. Lo script esegue solo comandi di lettura e scrive il log NOMEPC_data_ora.txt nella chiavetta. Dopo ogni passo
   preme Bloc Scorr: il gadget conta i cambi della spia e mostra l'avanzamento.
4. Alla fine lo script espelle la chiavetta; il gadget lo vede, si scollega e legge il log, che si può aprire sullo
   schermo, scaricare dalla pagina web (porta 8080) o copiare collegando il gadget al proprio PC come chiavetta.
"""
import os
import re
import threading
import time

import pygame

from core import fatdisk, hidkeys, usbgadget, webshare
from core import system as sysm
from core.framework import Screen
from core.ui import T, Button, ListView, rrect, text, wrap

from . import script

IMAGE_MB = 64
DRIVER_WAIT = 10         # secondi tra il riconoscimento del gadget e Win+R (driver di tastiera e chiavetta)
START_TIMEOUT = 60       # secondi senza nessun passo finito: probabilmente il comando non è partito
TOTAL_TIMEOUT = 20 * 60
MAX_LOG = 4 * 1024 * 1024
LOG_RE = re.compile(r"^(.+)_(\d{4})-(\d\d)-(\d\d)_(\d\d)(\d\d)\.txt$", re.I)


def cfg(mgr):
    c = mgr.ctx.config.setdefault("pcdiag", {})
    c.setdefault("layout", mgr.ctx.config.get("quickkeys", {}).get("layout", "IT"))
    return c


def image_path(mgr):
    return os.path.join(mgr.ctx.data_dir, "pcdiag.img")


def web_folder(mgr):
    return os.path.join(mgr.ctx.data_dir, "pcdiag-logs")


def ensure_image(mgr):
    p = image_path(mgr)
    if not os.path.exists(p):
        fatdisk.format_fat16(p, IMAGE_MB, script.LABEL)
    return p


def prepare_image(mgr):
    """Immagine pronta con la versione attuale dello script."""
    p = ensure_image(mgr)
    up = mgr.ctx.updater
    fatdisk.write_file(p, script.SCRIPT_NAME, script.build(up.version if up else "?").encode("utf-8"))
    return p


def log_info(name):
    m = LOG_RE.match(name)
    if not m:
        return name[:-4], ""
    pc, y, mo, d, h, mi = m.groups()
    return pc, f"{d}/{mo}/{y} {h}:{mi}"


def list_logs(mgr):
    """Log .txt nella chiavetta, dal più recente. Da chiamare solo quando la chiavetta non è collegata a un PC."""
    out = []
    for e in fatdisk.list_files(ensure_image(mgr)):
        n = e["name"]
        if e["hidden"] or not n.lower().endswith(".txt") or n.startswith(("._", "~$")):
            continue
        pc, when = log_info(n)
        out.append({"name": n, "entry": e, "pc": pc, "when": when, "size": e["size"]})
    m = LOG_RE.match
    return sorted(out, key=lambda x: (m(x["name"]).groups()[1:] if m(x["name"]) else (), x["name"]), reverse=True)


def read_log(mgr, log):
    return fatdisk.decode_text(fatdisk.read_file(image_path(mgr), log["entry"], MAX_LOG))


def delete_log(mgr, log):
    """Cancella il log e l'eventuale rapporto batteria dello stesso giro."""
    p = image_path(mgr)
    base = log["name"][:-4].lower()
    for e in fatdisk.list_files(p):
        if e["name"].lower() in (base + ".txt", base + "_batteria.html"):
            fatdisk.delete_file(p, e)


SECTION_RE = re.compile(r"^\[(\d+)/(\d+)\] (.+)$")
DENIED = ("accesso negato", "access is denied", "access denied", "negato.", "was denied", "requires elevation",
          "privilegi elevati", "privilegi di amministratore", "richiede l'elevazione")


def parse_log(txt):
    """(righe d'intestazione, [{title, lines, flag}]) a partire dal testo del log."""
    lines = txt.replace("\r", "").split("\n")
    head, sections, cur = [], [], None
    i = 0
    while i < len(lines):
        ln = lines[i]
        m = SECTION_RE.match(ln)
        if m and i > 0 and lines[i - 1].startswith("=====") and i + 1 < len(lines) and lines[i + 1].startswith("====="):
            if cur is not None and cur["lines"] and cur["lines"][-1].startswith("====="):
                cur["lines"].pop()
            cur = {"title": m.group(3), "lines": []}
            sections.append(cur)
            i += 2
            continue
        (cur["lines"] if cur is not None else head).append(ln)
        i += 1
    if head and head[-1].startswith("====="):
        head.pop()
    for s in sections:
        if s["lines"] and s["lines"][-1].startswith("====="):
            s["lines"].pop()
        while s["lines"] and not s["lines"][-1].strip():
            s["lines"].pop()
        body = "\n".join(s["lines"]).lower()
        s["flag"] = ("timeout" if "!! timeout" in body else "errore" if "!! errore" in body else
                     "admin" if any(k in body for k in DENIED) else "")
    return [h for h in head if h.strip()], sections


def icon_app(s, c, sz, col):
    """Monitor con una lente: controllo del PC."""
    cx, cy = c
    w = max(2, int(sz * 0.07))
    scr = pygame.Rect(0, 0, sz * 0.78, sz * 0.52)
    scr.center = (cx, cy - sz * 0.08)
    pygame.draw.rect(s, col, scr, w, border_radius=4)
    pygame.draw.line(s, col, (cx, scr.bottom), (cx, scr.bottom + sz * 0.12), w)
    pygame.draw.line(s, col, (cx - sz * 0.18, scr.bottom + sz * 0.13), (cx + sz * 0.18, scr.bottom + sz * 0.13), w)
    lc = (int(cx - sz * 0.06), int(scr.centery - sz * 0.03))
    r = int(sz * 0.12)
    pygame.draw.circle(s, col, lc, r, w)
    pygame.draw.line(s, col, (lc[0] + r * 0.7, lc[1] + r * 0.7), (lc[0] + r * 1.7, lc[1] + r * 1.7), w + 1)


class BigButton(Button):
    def __init__(self, rect, title, sub, cb, kind):
        super().__init__(rect, "", cb, kind)
        self.t, self.sub = title, sub

    def draw(self, s):
        super().draw(s)
        fg = T["text"] if self.enabled else T["muted"]
        text(s, self.t, (self.rect.centerx, self.rect.y + 24), 18, fg, bold=True, anchor="center")
        text(s, self.sub, (self.rect.centerx, self.rect.y + 48), 12, fg, anchor="center", maxw=self.rect.w - 16)


# ===================================================================== principale
class PcDiag(Screen):
    title = "Diagnostica PC"

    def __init__(self, mgr):
        super().__init__(mgr)
        self.state, self.n_logs = None, 0

    def enter(self):
        self.build()

        def job():
            st = usbgadget.status()
            return st, len(list_logs(self.mgr))
        self.mgr.run(job, self._got)

    def resume(self):
        try:
            self.n_logs = len(list_logs(self.mgr))
        except (OSError, ValueError):
            pass
        self.build()

    def _got(self, res):
        self.state, self.n_logs = res
        self.build()

    def build(self):
        b = self.body
        c = cfg(self.mgr)
        self.widgets = []
        if self.state == "overlay":
            self.widgets.append(Button((20, b.y + 150, b.w - 40, 44), "Abilita la USB-C (poi riavvia)",
                                       self.enable, "primary"))
            return
        if self.state == "reboot":
            self.widgets.append(Button((20, b.y + 150, b.w - 40, 44), "Riavvia ora", self.reboot, "primary"))
            return
        go = BigButton((12, b.y + 8, b.w - 24, 68), "Avvia diagnostica", "Collega la USB-C al PC Windows da controllare",
                       lambda: self.mgr.push(RunScreen(self.mgr)), "primary")
        go.enabled = self.state == "ok"
        w = (b.w - 36) // 2
        self.widgets += [
            go,
            Button((12, b.y + 172, w, 40), f"Log salvati ({self.n_logs})", lambda: self.mgr.push(LogsScreen(self.mgr))),
            Button((24 + w, b.y + 172, w, 40), "Chiavetta per il tuo PC", lambda: self.mgr.push(ExportScreen(self.mgr)),
                   size=13),
            Button((b.right - 104, b.y + 86, 92, 30), f"Layout {c['layout']}", self.toggle_layout, size=13),
        ]
        self.widgets[2].enabled = self.state == "ok"

    def draw_content(self, s):
        b = self.body
        if self.state is None:
            text(s, "Controllo della porta USB-C…", b.center, 14, T["muted"], anchor="center")
            return
        if self.state in ("overlay", "reboot"):
            msg = ("La porta USB-C non è ancora in modalità dispositivo. Abilitandola si aggiunge una riga a "
                   "config.txt; poi serve un riavvio." if self.state == "overlay" else
                   "La modalità dispositivo è abilitata in config.txt ma non ancora attiva: riavvia il gadget.")
            for i, ln in enumerate(wrap(msg, 14, b.w - 40)):
                text(s, ln, (b.x + 20, b.y + 30 + i * 20), 14)
            return
        text(s, "Layout della tastiera del PC", (b.x + 14, b.y + 90), 14)
        text(s, "Per digitare il comando di avvio", (b.x + 14, b.y + 108), 11, T["muted"])
        note = ("Solo lettura: nessuna riparazione. Il log (nome PC, data e ora) resta nella chiavetta del gadget, "
                "poi lo apri qui, lo scarichi dalla pagina web o lo copi sul tuo PC.")
        for i, ln in enumerate(wrap(note, 11, b.w - 28)[:3]):
            text(s, ln, (b.x + 14, b.y + 126 + i * 14), 11, T["muted"])

    def toggle_layout(self):
        c = cfg(self.mgr)
        c["layout"] = "US" if c["layout"] == "IT" else "IT"
        self.mgr.ctx.save_config()
        self.build()

    def enable(self):
        def do():
            ok, err = usbgadget.enable_overlay()
            if not ok:
                self.mgr.toast(f"Non riuscito: {err}")
                return
            self.state = "reboot"
            self.build()
        self.mgr.confirm("Abilitare la USB-C?", "Aggiungo 'dtoverlay=dwc2,dr_mode=peripheral' in config.txt. "
                         "L'alimentazione dalla USB-C continua a funzionare. Serve un riavvio.", "Abilita", do)

    def reboot(self):
        from apps.settings import do_power
        do_power(self.mgr, "reboot")


# ================================================================== esecuzione
PHASES = {
    "prep": "Preparo la chiavetta con lo script…",
    "host": "Collega il cavo USB-C al PC da controllare",
    "drivers": "PC collegato: attendo i driver di tastiera e chiavetta",
    "typing": "Apro PowerShell sul PC (Win+R)…",
    "start": "Attendo che lo script parta…",
    "run": "Diagnostica in corso: non usare il PC",
    "read": "Leggo il log…",
    "done": "Log pronto",
    "fail": "Interrotta",
}


class RunScreen(Screen):
    title = "Diagnostica in corso"

    def __init__(self, mgr):
        super().__init__(mgr)
        self.phase, self.steps, self.err, self.log = "prep", 0, "", None
        self.countdown, self.t0, self.t_end = 0, time.time(), None
        self.stop, self.retype, self.finish = threading.Event(), threading.Event(), threading.Event()
        self.running = False

    @property
    def n(self):
        return len(script.STEPS)

    def enter(self):
        self.running = True
        self.build()
        self.mgr.run(self.job, self.done)

    def leave(self):
        if self not in self.mgr.stack:
            self.stop.set()

    def go_back(self):
        if self.running:
            self.ask_stop()
        else:
            self.mgr.pop()

    def set_phase(self, ph, err=""):
        self.phase, self.err = ph, err or self.err
        self.mgr.dirty = True
        self.build_later = True

    # ------------------------------------------------------------ thread
    def job(self):
        before = set()
        leds = None
        try:
            img = prepare_image(self.mgr)
            before = {x["name"] for x in list_logs(self.mgr)}
            usbgadget.start("diag", img)
            for _ in range(30):
                try:
                    leds = usbgadget.Leds()
                    break
                except OSError:
                    time.sleep(0.1)
            self.set_phase("host")
            while usbgadget.host_state() != "configured":
                if self.stop.wait(0.5):
                    return self.fail("Interrotta")
            self.set_phase("drivers")
            for i in range(DRIVER_WAIT, 0, -1):
                self.countdown = i
                self.mgr.dirty = True
                if leds:
                    leds.poll()
                if self.stop.wait(1):
                    return self.fail("Interrotta")
            self.type_command()
            started = time.time()
            led_done_at = None
            while True:
                if self.stop.is_set():
                    return self.fail("Interrotta")
                k = min(leds.poll(0.5) if leds else 0, self.n)
                if not leds:
                    time.sleep(0.5)
                if k != self.steps:
                    self.steps = k
                    self.set_phase("run")
                if usbgadget.storage_loaded() is False:      # il PC ha espulso la chiavetta: lo script ha finito
                    break
                if self.steps >= self.n:
                    led_done_at = led_done_at or time.time()
                    if time.time() - led_done_at > 20:      # finito ma espulsione non riuscita
                        break
                if self.finish.is_set():
                    break
                if usbgadget.host_state() != "configured":
                    return self.fail("Cavo scollegato dal PC")
                if self.retype.is_set():
                    self.retype.clear()
                    self.type_command()
                    started = time.time()
                if self.steps == 0 and time.time() - started > START_TIMEOUT and self.phase != "start_slow":
                    self.set_phase("start_slow")
                if time.time() - self.t0 > TOTAL_TIMEOUT:
                    return self.fail("Tempo massimo superato")
            self.set_phase("read")
            if leds:
                leds.close()
                leds = None
            usbgadget.stop()
            time.sleep(0.3)
            logs = list_logs(self.mgr)
            new = [x for x in logs if x["name"] not in before]
            self.log = new[0] if new else None
            if not self.log:
                return self.fail("Nessun log nuovo nella chiavetta: lo script non è partito?")
            self.t_end = time.time()
            self.set_phase("done")
            return True
        except Exception as e:  # noqa: BLE001
            return self.fail(str(e))
        finally:
            if leds:
                leds.close()
            try:
                usbgadget.stop()
            except OSError:
                pass

    def type_command(self):
        self.set_phase("typing")
        layout = cfg(self.mgr)["layout"]
        hidkeys.type_sequence(hidkeys.WIN_R)
        time.sleep(1.5)
        seq, _ = hidkeys.prepare(script.COMMAND, layout, final_enter=True)
        hidkeys.type_sequence(seq, delay=0.015)
        self.set_phase("start")

    def fail(self, msg):
        self.t_end = time.time()
        self.set_phase("fail", msg)
        return False

    def done(self, _):
        self.running = False
        self.build()

    # ------------------------------------------------------------ interfaccia
    def update(self, now):
        if getattr(self, "build_later", False):
            self.build_later = False
            self.build()
        if self.running and int(now) != getattr(self, "_t", None):
            self._t = int(now)
            self.mgr.dirty = True

    def build(self):
        b = self.body
        w = (b.w - 36) // 2
        y = b.bottom - 50
        if self.running:
            self.title = "Diagnostica in corso"
            if self.phase in ("start", "start_slow", "run"):
                self.widgets = [Button((12, y, w, 42), "Scrivi di nuovo", self.retype.set, size=14),
                                Button((24 + w, y, w, 42), "Interrompi", self.ask_stop, "danger")]
                if self.phase == "run":
                    self.widgets[0] = Button((12, y, w, 42), "Ho finito", self.ask_finish, size=14)
            else:
                self.widgets = [Button((12, y, b.w - 24, 42), "Interrompi", self.ask_stop, "danger")]
            return
        self.title = "Diagnostica PC"
        if self.log:
            self.widgets = [Button((12, y, w, 42), "Chiudi", self.mgr.pop),
                            Button((24 + w, y, w, 42), "Apri il log", self.open_log, "primary")]
        else:
            self.widgets = [Button((12, y, w, 42), "Chiudi", self.mgr.pop),
                            Button((24 + w, y, w, 42), "Riprova", self.again, "primary")]

    def ask_stop(self):
        self.mgr.confirm("Interrompere?", "Il gadget si scollega dal PC. Sul PC chiudi la finestra di PowerShell.",
                         "Interrompi", self.stop.set, True)

    def ask_finish(self):
        self.mgr.confirm("Leggere il log adesso?", "Fallo solo se sul PC lo script ha scritto \"Fatto\" ma il gadget "
                         "non se n'è accorto.", "Leggi", self.finish.set)

    def again(self):
        self.mgr.pop()
        self.mgr.push(RunScreen(self.mgr))

    def open_log(self):
        try:
            self.mgr.push(LogView(self.mgr, self.log))
        except (OSError, ValueError) as e:
            self.mgr.toast(f"Non riuscito: {e}")

    def draw_content(self, s):
        b = self.body
        ph = self.phase
        card = pygame.Rect(b.x + 12, b.y + 8, b.w - 24, 44)
        rrect(s, T["surface"], card, 10)
        col = (T["ok"] if ph == "done" else T["danger"] if ph == "fail" else
               T["accent"] if ph in ("run", "read") else T["warn"])
        pygame.draw.circle(s, col, (card.x + 22, card.centery), 8)
        msg = PHASES.get(ph, PHASES["start"])
        if ph == "drivers":
            msg += f" ({self.countdown} s)"
        if ph == "fail":
            msg = self.err or msg
        text(s, msg, (card.x + 40, card.centery), 14, anchor="midleft", maxw=card.w - 50)

        # barra di avanzamento
        bar = pygame.Rect(b.x + 20, card.bottom + 18, b.w - 40, 14)
        rrect(s, T["surface2"], bar, 7)
        frac = 1 if ph == "done" else self.steps / self.n
        if frac > 0:
            rrect(s, T["ok"] if ph == "done" else T["accent"], pygame.Rect(bar.x, bar.y, max(14, bar.w * frac), bar.h), 7)
        el = int((self.t_end or time.time()) - self.t0)
        text(s, f"Passi {self.steps if ph != 'done' else self.n}/{self.n}", (bar.x, bar.bottom + 6), 12, T["muted"])
        text(s, f"{el // 60}:{el % 60:02d}", (bar.right, bar.bottom + 6), 12, T["muted"], anchor="topright")

        y = bar.bottom + 30
        if ph == "run" and self.steps < self.n:
            text(s, "Ora: " + script.STEPS[self.steps][0], (b.x + 20, y), 15, maxw=b.w - 40)
            if self.steps + 1 < self.n:
                text(s, "Poi: " + script.STEPS[self.steps + 1][0], (b.x + 20, y + 22), 12, T["muted"], maxw=b.w - 40)
            return
        if ph == "done" and self.log:
            text(s, self.log["name"], (b.x + 20, y), 15, bold=True, maxw=b.w - 40)
            text(s, f"{self.log['size'] // 1024 + 1} KB · salvato nella chiavetta del gadget", (b.x + 20, y + 22), 12,
                 T["muted"])
            text(s, "Sul PC puoi chiudere PowerShell e staccare il cavo.", (b.x + 20, y + 42), 12, T["muted"])
            return
        tips = {
            "host": "Il gadget si presenta come tastiera e chiavetta PIDIAG. Usa la porta USB-C del gadget.",
            "drivers": "La prima volta su un PC Windows installa i driver: attendi qualche secondo.",
            "start": "Sul PC si apre PowerShell e compare [1/%d]. Se non succede, tocca \"Scrivi di nuovo\"." % self.n,
            "start_slow": "Nessun passo ancora finito. Controlla sul PC: la finestra Esegui potrebbe essere bloccata "
                          "dai criteri, o la chiavetta PIDIAG non ancora pronta. Tocca \"Scrivi di nuovo\".",
            "run": "Lo script è finito: attendo che la chiavetta venga espulsa.",
            "fail": "Se il log è stato scritto in parte lo trovi comunque in Log salvati.",
        }
        tip = tips.get(ph)
        if tip:
            for i, ln in enumerate(wrap(tip, 12, b.w - 40)[:4]):
                text(s, ln, (b.x + 20, y + i * 16), 12, T["muted"])


# ======================================================================== log
class LogsScreen(Screen):
    title = "Log salvati"

    def __init__(self, mgr):
        super().__init__(mgr)
        self.logs = []

    def enter(self):
        self.load()

    def resume(self):
        self.load()

    def load(self):
        try:
            self.logs = list_logs(self.mgr)
        except (OSError, ValueError) as e:
            self.logs = []
            self.mgr.toast(f"Chiavetta illeggibile: {e}")
        self.build()

    def build(self):
        a, b = self.area, self.body
        web = webshare.get(web_folder(self.mgr), "Log Diagnostica PC")
        items = []
        if web.active:
            ips = sysm.ip_addresses()
            urls = ", ".join(f"http://{ip}:{webshare.PORT}" for ip in ips) or f"http://{sysm.hostname()}.local:8080"
            mins = max(0, int((web.until - time.time()) / 60))
            items.append({"t": f"Pagina web attiva per {mins} min: {urls}", "web": True, "static": True})
        for lg in self.logs:
            items.append({"t": lg["pc"], "sub": f"{lg['when']} · {lg['size'] // 1024 + 1} KB", "log": lg})
        self.widgets = [
            ListView(b, items, 44, render=_log_row, empty_text="Nessun log: avvia una diagnostica",
                     on_select=self.open),
            Button((a.right - 150, a.y + 6, 142, 28), "Spegni web" if web.active else "Condividi via web",
                   self.toggle_web, size=12),
        ]

    def open(self, it):
        try:
            self.mgr.push(LogView(self.mgr, it["log"]))
        except (OSError, ValueError) as e:
            self.mgr.toast(f"Non riuscito: {e}")

    def toggle_web(self):
        web = webshare.get(web_folder(self.mgr), "Log Diagnostica PC")
        if web.active:
            web.stop()
        else:
            try:
                sync_web(self.mgr, self.logs)
                web.start()
            except OSError as e:
                self.mgr.toast(f"Impossibile avviare la pagina web: {e}")
        self.build()


def sync_web(mgr, logs):
    """Copia i log dalla chiavetta alla cartella servita dalla pagina web (testo UTF-8)."""
    d = web_folder(mgr)
    os.makedirs(d, exist_ok=True)
    keep = {lg["name"] for lg in logs}
    for f in os.listdir(d):
        if f not in keep:
            os.remove(os.path.join(d, f))
    for lg in logs:
        with open(os.path.join(d, lg["name"]), "w", encoding="utf-8") as f:
            f.write(read_log(mgr, lg))


def _log_row(s, r, it):
    if it.get("web"):
        for i, ln in enumerate(wrap(it["t"], 12, r.w - 28)[:2]):
            text(s, ln, (r.x + 14, r.centery - 8 + i * 16), 12, T["accent2"], anchor="midleft")
        return
    text(s, it["t"], (r.x + 14, r.centery - 9), 15, anchor="midleft", maxw=r.w - 40)
    text(s, it["sub"], (r.x + 14, r.centery + 10), 12, T["muted"], anchor="midleft", maxw=r.w - 40)
    pygame.draw.lines(s, T["muted"], False, [(r.right - 18, r.centery - 5), (r.right - 13, r.centery),
                                             (r.right - 18, r.centery + 5)], 2)


FLAGS = {"timeout": ("tempo scaduto", "warn"), "errore": ("errore", "danger"),
         "admin": ("in parte: serve amministratore", "muted")}


class LogView(Screen):
    """Log diviso per passi: intestazione in alto, tocco su un passo per leggerne l'output."""

    def __init__(self, mgr, log, content=None):
        super().__init__(mgr)
        self.log = log
        self.title = f"{log['pc']} · {log['when']}" if log["when"] else log["pc"]
        self.head, self.sections = parse_log(content if content is not None else read_log(mgr, log))

    def build(self):
        b = self.body
        items = [{"t": h, "head": True, "static": True} for h in self.head[:3]]
        for sec in self.sections:
            n = len([x for x in sec["lines"] if x.strip()])
            flag = FLAGS.get(sec["flag"])
            items.append({"t": sec["title"], "sub": f"{n} righe", "flag": flag, "sec": sec})
        bw = (b.w - 36) // 2
        self.widgets = [
            ListView((b.x, b.y, b.w, b.h - 54), items, 40, render=_sec_row,
                     on_select=lambda it: self.mgr.push(SectionView(self.mgr, it["sec"]))),
            Button((12, b.bottom - 48, bw, 40), "Elimina", self.delete, "danger"),
            Button((24 + bw, b.bottom - 48, bw, 40), "Condividi via web", self.share, "primary", size=13),
        ]

    def share(self):
        web = webshare.get(web_folder(self.mgr), "Log Diagnostica PC")
        try:
            sync_web(self.mgr, list_logs(self.mgr))
            web.start()
        except (OSError, ValueError) as e:
            self.mgr.toast(f"Impossibile avviare la pagina web: {e}")
            return
        ips = sysm.ip_addresses()
        url = f"http://{ips[0]}:{webshare.PORT}" if ips else f"http://{sysm.hostname()}.local:8080"
        self.mgr.toast(f"Apri {url} dal telefono o dal PC (30 min)", 6)

    def delete(self):
        def do():
            try:
                delete_log(self.mgr, self.log)
            except (OSError, ValueError) as e:
                self.mgr.toast(f"Non riuscito: {e}")
                return
            self.mgr.pop()
            self.mgr.toast("Log eliminato")
        self.mgr.confirm("Eliminare il log?", self.log["name"], "Elimina", do, True)


def _sec_row(s, r, it):
    if it.get("head"):
        text(s, it["t"], (r.x + 14, r.centery), 12, T["muted"], anchor="midleft", maxw=r.w - 28)
        return
    right = r.right - 26
    if it["flag"]:
        lab, col = it["flag"]
        rr = text(s, lab, (right, r.centery), 11, T[col], anchor="midright")
        right = rr.x - 8
    text(s, it["t"], (r.x + 14, r.centery - 8), 14, anchor="midleft", maxw=right - r.x - 14)
    text(s, it["sub"], (r.x + 14, r.centery + 10), 11, T["muted"], anchor="midleft")
    pygame.draw.lines(s, T["muted"], False, [(r.right - 18, r.centery - 5), (r.right - 13, r.centery),
                                             (r.right - 18, r.centery + 5)], 2)


class SectionView(Screen):
    def __init__(self, mgr, sec):
        super().__init__(mgr)
        self.sec = sec
        self.title = sec["title"]

    def build(self):
        b = self.body
        lines = []
        for ln in self.sec["lines"][:3000]:
            ln = ln.rstrip()
            lines += wrap(ln, 11, b.w - 26) if ln else [""]
        self.widgets = [ListView(b, [{"t": ln, "static": True} for ln in lines], 15, render=_text_row)]


def _text_row(s, r, it):
    t = it["t"]
    col = T["warn"] if t.startswith("!!") else T["text"]
    text(s, t, (r.x + 10, r.centery), 11, col, anchor="midleft")


# ============================================================ chiavetta al PC
class ExportScreen(Screen):
    """La chiavetta PIDIAG sul proprio PC, per copiare i log (e caricarli in chat)."""
    title = "Chiavetta per il tuo PC"

    def __init__(self, mgr):
        super().__init__(mgr)
        self.host, self.ready = "?", False

    def enter(self):
        self.build()

        def job():
            usbgadget.start("storage", prepare_image(self.mgr))

        def done(_):
            self.ready = True
        self.mgr.run(job, done, "Preparo la chiavetta…")

    def leave(self):
        if self not in self.mgr.stack:
            try:
                usbgadget.stop()
            except OSError:
                pass

    def update(self, now):
        if int(now) != getattr(self, "_t", None):
            self._t = int(now)
            h = usbgadget.host_state()
            if h != self.host:
                self.host = h
                self.mgr.dirty = True

    def build(self):
        b = self.body
        self.widgets = [Button((12, b.bottom - 50, b.w - 24, 42), "Fine", self.mgr.pop, "primary")]

    def draw_content(self, s):
        b = self.body
        card = pygame.Rect(b.x + 12, b.y + 8, b.w - 24, 44)
        rrect(s, T["surface"], card, 10)
        connected = self.host == "configured"
        msg = (f"Collegata: sul PC apri la chiavetta {script.LABEL}" if connected else
               "In attesa del PC: collega il cavo USB-C" if self.ready else "Avvio…")
        pygame.draw.circle(s, T["ok"] if connected else T["warn"], (card.x + 22, card.centery), 8)
        text(s, msg, (card.x + 40, card.centery), 14, anchor="midleft", maxw=card.w - 50)
        steps = ["1. Copia i file NOMEPC_data_ora.txt (e l'eventuale rapporto batteria .html) sul tuo PC.",
                 "2. Caricali in chat o allegali al ticket.",
                 "3. Puoi cancellarli dalla chiavetta; su Windows usa \"Espelli\" prima di staccare."]
        y = card.bottom + 10
        for st in steps:
            for ln in wrap(st, 13, b.w - 40):
                text(s, ln, (b.x + 20, y), 13)
                y += 17
            y += 3
        note = "Nella chiavetta c'è anche diag.ps1: lo script si può leggere e avviare a mano (solo lettura)."
        for i, ln in enumerate(wrap(note, 11, b.w - 40)):
            text(s, ln, (b.x + 20, y + i * 14), 11, T["muted"])


APP = {"name": "Diagnostica PC", "icon": icon_app, "color": (200, 120, 50), "order": 8, "screen": PcDiag}
