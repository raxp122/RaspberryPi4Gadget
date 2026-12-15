"""Parti comuni del Tester stampanti: configurazione, disegno, righe dello stato, stampa di prova, report e storico."""
import threading
import time

import pygame

from core import history
from core import printdiag as pd
from core import system as sysm
from core.framework import Screen
from core.keyboard import Keyboard
from core.ui import T, ListView, text

from apps.nettest import report as rp
from apps.nettest.common import Detail, status_icon
from apps.nettest.history import KINDS, ST

ROW_H = 43


def prn_cfg(mgr):
    cfg = mgr.ctx.config.setdefault("printtest", {})
    cfg.setdefault("jack", {})
    cfg.setdefault("recent", [])
    cfg.setdefault("lpr_queue", "lp")
    cfg.setdefault("community", "public")
    return cfg


def icon_printer(s, c, sz, col):
    """Icona dell'app: stampante con il foglio che esce."""
    cx, cy = c
    w = int(sz * 0.8)
    lw = max(2, int(sz * 0.07))
    paper = pygame.Rect(0, 0, int(w * 0.56), int(sz * 0.3))
    paper.midbottom = (cx, cy - int(sz * 0.08))
    pygame.draw.rect(s, col, paper, lw)
    body = pygame.Rect(0, 0, w, int(sz * 0.34))
    body.midtop = (cx, cy - int(sz * 0.12))
    pygame.draw.rect(s, col, body, border_radius=3)
    out = pygame.Rect(0, 0, int(w * 0.56), int(sz * 0.26))
    out.midtop = (cx, body.bottom - lw)
    pygame.draw.rect(s, col, out, lw)
    for i in range(2):
        y = out.y + int(out.h * (0.4 + i * 0.3))
        pygame.draw.line(s, col, (out.x + lw * 2, y), (out.right - lw * 2, y), max(1, lw // 2))


# ------------------------------------------------------------------ righe e testi
IPP_REASONS = {"media-empty": "carta esaurita", "media-needed": "manca la carta", "media-jam": "carta inceppata",
               "media-low": "carta in esaurimento",
               "toner-empty": "toner esaurito", "toner-low": "toner in esaurimento",
               "marker-supply-empty": "materiale di consumo esaurito", "marker-supply-low": "materiale in esaurimento",
               "door-open": "sportello aperto", "cover-open": "coperchio aperto",
               "input-tray-missing": "cassetto mancante",
               "output-area-full": "vassoio di uscita pieno", "paused": "in pausa", "offline": "offline",
               "shutdown": "spenta", "connecting-to-device": "in connessione", "spool-area-full": "memoria piena"}


def ipp_reasons(vals):
    out = []
    for v in vals or []:
        if v == "none":
            continue
        base = v.rsplit("-", 1)[0] if v.endswith(("-report", "-warning", "-error")) else v
        out.append(IPP_REASONS.get(base, v))
    return out


def state_rows(snmp, ipp):
    """Righe e avvisi dallo stato SNMP e IPP. Ritorna (st, sommario, righe, avvisi, modello)."""
    rows, hints = [], []
    model = ""
    st = "ok"
    if snmp and snmp.get("ok"):
        model = snmp["model"] or snmp["descr"].split(";")[0][:60]
        rows.append(("Modello (SNMP)", model or "—"))
        for k, lab in (("name", "Nome"), ("location", "Posizione"), ("serial", "Numero di serie")):
            if snmp.get(k):
                rows.append((lab, snmp[k]))
        if snmp["status"] or snmp["dev_status"]:
            rows.append(("Stato", " · ".join(x for x in (snmp["status"], snmp["dev_status"]) if x)))
        if snmp["display"]:
            rows.append(("Messaggio sul display", snmp["display"]))
        if snmp["pages"] is not None:
            rows.append(("Pagine stampate", f"{snmp['pages']:,}".replace(",", ".")))
        for sp in snmp["supplies"]:
            lvl = f"{sp['pct']}%" if sp["pct"] is not None else ("presente" if sp["level"] == -3 else "livello ignoto")
            rows.append((sp["name"] or "Materiale", lvl))
            if sp["pct"] is not None and sp["pct"] <= 10:
                hints.append(f"{sp['name']}: {sp['pct']}%")
        rows.append(("SNMP", f"risponde ({snmp['version']}, community di sola lettura)"))
        if snmp["errors"]:
            hints.insert(0, "La stampante segnala: " + ", ".join(snmp["errors"]))
            st = "warn"
    else:
        rows.append(("SNMP", (snmp or {}).get("error") or "non provato"))
    if ipp and ipp.get("ok"):
        a = ipp["attrs"]
        mm = (a.get("printer-make-and-model") or [""])[0]
        model = model or mm
        rows.append(("Modello (IPP)", mm or "—"))
        state = IPP_STATE_IT.get((a.get("printer-state") or [0])[0], "?")
        rows.append(("Stato IPP", state))
        reasons = ipp_reasons(a.get("printer-state-reasons"))
        if reasons:
            rows.append(("Segnalazioni IPP", ", ".join(reasons)))
            if not (snmp and snmp.get("errors")):
                hints.append("La stampante segnala: " + ", ".join(reasons))
            st = "warn"
        msg = (a.get("printer-state-message") or [""])[0]
        if msg:
            rows.append(("Messaggio IPP", msg))
        fmts = [f.replace("application/", "") for f in a.get("document-format-supported") or []]
        if fmts:
            rows.append(("Formati accettati", ", ".join(fmts[:8])))
        rows.append(("Percorso IPP", ipp["path"]))
    elif ipp is not None:
        rows.append(("IPP", ipp.get("error") or "nessuna risposta"))
    if state_is_stopped(ipp):
        st = "fail"
    if not (snmp and snmp.get("ok")) and not (ipp and ipp.get("ok")):
        return "warn", "Stato non leggibile (SNMP e IPP non rispondono)", rows, hints, model
    summary = model or "Modello sconosciuto"
    if hints:
        summary += " · " + hints[0].replace("La stampante segnala: ", "")
    return st, summary, rows, hints, model


IPP_STATE_IT = {3: "pronta", 4: "in stampa", 5: "ferma"}


def state_is_stopped(ipp):
    return bool(ipp and ipp.get("ok") and (ipp["attrs"].get("printer-state") or [0])[0] == 5)


def port_rows(res):
    """Righe dei controlli delle porte e stato complessivo."""
    rows, bad, open_ = [], [], set()
    for port, name, r in res:
        st, txt = pd.port_verdict(r)
        rows.append((f"{port} · {name}", txt))
        if r["ok"]:
            open_.add(port)
        elif st == "fail":
            bad.append(port)
    return rows, open_, bad


# ------------------------------------------------------------ elenco dei controlli
class CheckList(Screen):
    """Elenco dei controlli con icona di stato, come nel Tester rete."""
    names = {}
    row_h = ROW_H

    def __init__(self, mgr):
        super().__init__(mgr)
        self.next_tick = 0

    def changed(self):
        self.mgr.dirty = True

    def _list(self, rect):
        old = self.widgets[0].offset if self.widgets else 0
        lv = ListView(rect, [{"key": k} for k in self.diag.order], self.row_h, render=self._row, on_select=self.open_row)
        lv.offset = min(old, lv.max_offset())
        return lv

    def _row(self, s, r, it):
        c = self.diag.get(it["key"])
        status_icon(c["st"])(s, (r.x + 24, r.centery), 20)
        x, right = r.x + 46, r.right - 30
        if c["rows"] or c["hints"] or it["key"] in self.tappable():
            pygame.draw.lines(s, T["muted"], False, [(r.right - 18, r.centery - 5), (r.right - 13, r.centery),
                                                     (r.right - 18, r.centery + 5)], 2)
        text(s, self.names[it["key"]], (x, r.centery - 9), 14, anchor="midleft", maxw=right - x)
        col = {"ok": T["ok"], "warn": T["warn"], "fail": T["danger"]}.get(c["st"], T["muted"])
        text(s, c["sum"] or ("In attesa" if c["st"] == "wait" else ""), (x, r.centery + 10), 12, col,
             anchor="midleft", maxw=right - x)

    def tappable(self):
        return ()

    def open_row(self, it):
        c = self.diag.get(it["key"])
        if c["rows"] or c["hints"]:
            self.mgr.push(Detail(self.mgr, self.names[it["key"]], c["rows"], c["hints"]))

    def update(self, now):
        if now >= self.next_tick and any(self.diag.get(k)["st"] == "run" for k in self.diag.order):
            self.next_tick = now + 0.5
            self.mgr.dirty = True

    def report(self, head, label="", extra=()):
        def done(lab):
            lab = lab.strip()
            content = rp.build(self.mgr, self.diag, lab, self.diag.order, self.names, head.upper(), extra)
            short = rp.summary(self.mgr, self.diag, lab, self.diag.order, self.names, head,
                               {"prn": ("Indirizzo", "MAC"), "find": ("IP della stampante", "MAC"),
                                "srv": ("Indirizzo",)})
            name = rp.save(self.mgr, content, lab)
            self.mgr.toast("Report salvato")
            self.mgr.push(rp.ReportView(self.mgr, name, content, short))
        self.mgr.push(Keyboard(self.mgr, "Nome stampante / ufficio (facoltativo)", done, initial=label,
                               ok_label="Salva"))

    def record(self, mode, printer, model, extra=None):
        """Voce nello storico delle stampanti (data/history-print.jsonl)."""
        checks = {k: self.diag.get(k) for k in self.diag.order}
        e = {"mode": mode, "printer": printer or "", "model": model or "",
             "status": {k: c["st"] for k, c in checks.items()}, "summary": {k: c["sum"] for k, c in checks.items()},
             "names": {k: self.names[k] for k in self.diag.order}}
        e.update(extra or {})
        try:
            history.add(self.mgr.ctx.data_dir, "print", e)
        except OSError:
            pass


# ----------------------------------------------------------------- storico
MODES = {"direct": "cavo diretto", "jack": "presa a muro"}


def _title(e):
    return f"{e.get('printer') or 'Stampante non trovata'}" + (f" · {e['model']}" if e.get("model") else "")


def _sub(e):
    parts = [history.when(e["t"]), MODES.get(e.get("mode"), "")]
    if e.get("switch") or e.get("port"):
        parts.append(f"{e.get('switch') or '?'} {e.get('port') or ''}".strip())
    bad = [k for k, v in (e.get("status") or {}).items() if v in ("warn", "fail")]
    if bad:
        parts.append(f"{len(bad)} avvisi")
    return " · ".join(p for p in parts if p)


def _rows(e):
    rows = [("Data e ora", history.when(e["t"])), ("Modalità", MODES.get(e.get("mode"), "—")),
            ("Stampante", e.get("printer") or "—"), ("Modello", e.get("model") or "—")]
    for k, lab in (("mac", "MAC"), ("switch", "Switch"), ("port", "Porta"), ("vlan", "VLAN"), ("ip", "IP del tester"),
                   ("server", "Print server")):
        if e.get(k):
            rows.append((lab, str(e[k])))
    for k, name in (e.get("names") or {}).items():
        st = (e.get("status") or {}).get(k)
        if st:
            rows.append((f"{name} [{ST.get(st, st)}]", (e.get("summary") or {}).get(k) or "—"))
    return rows


KINDS["print"] = {"title": "Storico stampanti", "row_title": _title, "row_sub": _sub, "rows": _rows,
                  "hints": lambda e: [s for k, s in (e.get("summary") or {}).items()
                                      if (e.get("status") or {}).get(k) in ("warn", "fail")]}


# ------------------------------------------------------------- stampa di prova
class PrintMenu(Screen):
    """Scelta del tipo di stampa di prova. ports = porte aperte (None = sconosciute), ipp = risultato ipp_info."""
    title = "Stampa di prova"

    def __init__(self, mgr, ip, ports=None, ipp=None):
        super().__init__(mgr)
        self.ip, self.ports, self.ipp = ip, ports, ipp
        self.title = f"Stampa di prova · {ip}"

    def _open(self, port):
        return self.ports is None or port in self.ports

    def build(self):
        fmts = (self.ipp or {}).get("attrs", {}).get("document-format-supported") or []
        pdf = not fmts or "application/pdf" in fmts
        queue = prn_cfg(self.mgr)["lpr_queue"]
        items = [
            {"title": "Pagina di testo (porta 9100)",
             "subtitle": "PJL/PCL: la capiscono quasi tutte le laser da ufficio",
             "act": self.raw, "ok": self._open(9100)},
            {"title": "Pagina PDF via IPP (porta 631)",
             "subtitle": "Stampanti recenti, senza driver" + ("" if pdf else " · PDF non dichiarato"),
             "act": self.ipp_pdf, "ok": self._open(631)},
            {"title": f"Pagina di testo via LPD (coda '{queue}')",
             "subtitle": "Porta 515 · stampanti vecchie e print server Unix", "act": self.lpr,
             "ok": self._open(515)},
            {"title": "Etichetta ZPL (porta 9100)", "subtitle": "Stampanti di etichette Zebra e compatibili",
             "act": self.zpl, "ok": self._open(9100)},
            {"title": "Cambia la coda LPD", "subtitle": f"Ora: {queue} (molte stampanti accettano qualsiasi nome)",
             "act": self.queue, "ok": True},
        ]
        for it in items:
            if not it["ok"]:
                it["subtitle"] = "Porta chiusa o filtrata: probabilmente non funziona"
                it["subtitle_color"] = T["warn"]
        self.widgets = [ListView(self.body, items, 50, on_select=lambda it: it["act"]())]

    def _send(self, label, fn):
        def done(r):
            if r["ok"]:
                self.mgr.toast("Inviata: controlla che esca il foglio", 4)
            else:
                self.mgr.push(Detail(self.mgr, label, [("Esito", r["error"])],
                                     ["La stampante non ha accettato il lavoro: prova un altro metodo"]))
        self.mgr.run(fn, done, f"{label}…")

    def raw(self):
        host = sysm.hostname()
        self._send("Stampa su 9100", lambda: pd.raw_send(
            self.ip, pd.pcl_job(pd.test_lines(self.ip, "porta 9100 (PJL/PCL)", host))))

    def zpl(self):
        self._send("Etichetta ZPL", lambda: pd.raw_send(self.ip, pd.zpl_label(self.ip, sysm.hostname())))

    def ipp_pdf(self):
        path = (self.ipp or {}).get("path") or "/ipp/print"

        def job():
            data = pd.pdf_page(pd.test_lines(self.ip, f"IPP {path} (PDF)", sysm.hostname()))
            r = pd.ipp_print(self.ip, data, path=path)
            if not r["ok"] and r.get("status") == 0x040A:
                r["error"] = "La stampante non accetta PDF via IPP: usa la pagina di testo sulla 9100"
            return r
        self._send("Stampa IPP", job)

    def lpr(self):
        q = prn_cfg(self.mgr)["lpr_queue"]
        self._send("Stampa LPD", lambda: pd.lpr_print(
            self.ip, pd.pcl_job(pd.test_lines(self.ip, f"LPD coda {q}", sysm.hostname())), q,
            host=sysm.hostname()[:31] or "tester"))

    def queue(self):
        def done(v):
            prn_cfg(self.mgr)["lpr_queue"] = v.strip() or "lp"
            self.mgr.ctx.save_config()
            self.build()
        self.mgr.push(Keyboard(self.mgr, "Nome della coda LPD", done, initial=prn_cfg(self.mgr)["lpr_queue"]))


def run_bg(fn):
    threading.Thread(target=fn, daemon=True).start()


def now_s():
    return time.strftime("%H:%M:%S")
