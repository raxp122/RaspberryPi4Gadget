"""IP attesi (POS, stampanti, casse…): lista locale da confrontare con la scansione della rete.

La lista resta solo sul Pi (config.json, `nettest.expected`). Si compila a mano oppure importando un file
`ip-attesi.csv` (o .txt) dalla chiavetta della Tastiera Rapida, una riga per dispositivo: `ip;nome;mac`
(nome e MAC facoltativi, separatori ; , o tabulazione).
"""
import ipaddress
import os
import re

from core import fatdisk
from core import netdiag as nd
from core.framework import Screen
from core.keyboard import Keyboard
from core.ui import T, Button, ListView, text, wrap

from .common import net_cfg

IMPORT_NAMES = ("ip-attesi.csv", "ip-attesi.txt", "ip_attesi.csv", "ip_attesi.txt")


def expected(mgr):
    return net_cfg(mgr).setdefault("expected", [])


def norm_mac(m):
    h = re.sub(r"[^0-9a-fA-F]", "", m or "").lower()
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else ""


def parse_lines(txt):
    """Righe 'ip;nome;mac' -> lista di dispositivi validi, e righe scartate."""
    out, bad = [], 0
    for line in txt.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in re.split(r"[;,\t]", line)]
        if not nd.valid_ip(parts[0]):
            bad += 1 if any(ch.isdigit() for ch in parts[0]) else 0  # l'intestazione non conta come errore
            continue
        out.append({"ip": parts[0], "name": parts[1] if len(parts) > 1 else "",
                    "mac": norm_mac(parts[2]) if len(parts) > 2 else ""})
    return out, bad


def import_from_drive(mgr):
    """Cerca il file nella chiavetta della Tastiera Rapida. Ritorna (aggiunti, aggiornati, scartati) o errore."""
    img = os.path.join(mgr.ctx.data_dir, "quickkeys.img")
    if not os.path.exists(img):
        raise RuntimeError("Chiavetta della Tastiera Rapida non ancora creata")
    files = {e["name"].lower(): e for e in fatdisk.list_files(img)}
    entry = next((files[n] for n in IMPORT_NAMES if n in files), None)
    if not entry:
        raise RuntimeError("Nella chiavetta non c'è ip-attesi.csv")
    items, bad = parse_lines(fatdisk.decode_text(fatdisk.read_file(img, entry)))
    lst = expected(mgr)
    by_ip = {e["ip"]: e for e in lst}
    added = updated = 0
    for it in items:
        if it["ip"] in by_ip:
            by_ip[it["ip"]].update({k: v for k, v in it.items() if v})
            updated += 1
        else:
            lst.append(it)
            by_ip[it["ip"]] = it
            added += 1
    lst.sort(key=lambda e: ipaddress.IPv4Address(e["ip"]))
    mgr.ctx.save_config()
    return added, updated, bad


def compare(found, network, mine, exp_list):
    """Confronta la scansione con la lista. found = [(ip, mac)].
    Ritorna dict con present, wrong_mac, missing, unknown, free (lista di IP liberi)."""
    net = ipaddress.IPv4Network(network, strict=False)
    seen = dict(found)
    exp = [e for e in exp_list if ipaddress.IPv4Address(e["ip"]) in net]
    exp_ips = {e["ip"] for e in exp}
    res = {"present": [], "wrong_mac": [], "missing": [], "unknown": [], "free": []}
    for e in exp:
        mac = seen.get(e["ip"])
        if not mac:
            res["missing"].append(e)
        elif e.get("mac") and e["mac"] != mac:
            res["wrong_mac"].append(dict(e, seen_mac=mac))
        else:
            res["present"].append(dict(e, seen_mac=mac))
    res["unknown"] = [(ip, mac) for ip, mac in found if ip not in exp_ips]
    gw_like = {str(net.network_address + 1), str(net.broadcast_address - 1)}
    res["free"] = [str(h) for h in net.hosts()
                   if str(h) not in seen and str(h) not in exp_ips and str(h) != mine and str(h) not in gw_like]
    return res


def ranges(ips):
    """['10.0.0.5','10.0.0.6','10.0.0.7','10.0.0.9'] -> '10.0.0.5-7, 10.0.0.9'."""
    out, start, prev = [], None, None
    for ip in ips:
        n = int(ipaddress.IPv4Address(ip))
        if prev is not None and n == prev + 1:
            prev = n
            continue
        if start is not None:
            out.append((start, prev))
        start = prev = n
    if start is not None:
        out.append((start, prev))
    txt = []
    for a, b in out:
        sa = str(ipaddress.IPv4Address(a))
        txt.append(sa if a == b else f"{sa}-{str(ipaddress.IPv4Address(b)).rsplit('.', 1)[1]}")
    return ", ".join(txt)


# ================================================================== schermate
class ExpectedScreen(Screen):
    title = "IP attesi"

    def build(self):
        a = self.area
        items = [{"title": f"{e['ip']}  {e.get('name') or ''}".strip(),
                  "sub": e.get("mac") or "MAC non indicato", "i": i} for i, e in enumerate(expected(self.mgr))]
        items.append({"title": "+ Aggiungi dispositivo", "sub": "IP, nome e MAC (facoltativo)", "i": None})
        self.widgets = [
            ListView(self.body, items, 44, render=_row,
                     on_select=lambda it: self.mgr.push(ExpectedEdit(self.mgr, it["i"]))),
            Button((a.right - 186, a.y + 6, 92, 28), "Importa", self.do_import, size=13),
            Button((a.right - 88, a.y + 6, 80, 28), "Svuota", self.clear, size=13),
        ]

    def resume(self):
        self.build()

    def do_import(self):
        def done(res):
            added, updated, bad = res
            self.build()
            self.mgr.toast(f"Importati {added} nuovi, {updated} aggiornati" + (f", {bad} righe non valide" if bad else ""),
                           4)

        def job():
            try:
                return import_from_drive(self.mgr)
            except (RuntimeError, OSError, ValueError) as e:
                raise RuntimeError(str(e)) from None
        self.mgr.confirm("Importare dalla chiavetta?",
                         "Copia ip-attesi.csv nella chiavetta della Tastiera Rapida (righe: ip;nome;mac). "
                         "I dispositivi già presenti vengono aggiornati.", "Importa",
                         lambda: self.mgr.run(job, done, "Importazione…"))

    def clear(self):
        def do():
            net_cfg(self.mgr)["expected"] = []
            self.mgr.ctx.save_config()
            self.build()
        self.mgr.confirm("Svuotare la lista?", "Tutti gli IP attesi verranno eliminati da questo dispositivo.",
                         "Svuota", do, True)

    def draw_content(self, s):
        if not expected(self.mgr):
            b = self.body
            for i, ln in enumerate(wrap("Elenca qui i dispositivi con IP fisso (POS, stampanti, casse, controller). "
                                        "La scansione della rete li segnala come presenti, assenti o con un MAC diverso, "
                                        "e mostra gli IP liberi.", 12, b.w - 40)):
                text(s, ln, (b.x + 20, b.y + 70 + i * 17), 12, T["muted"])


def _row(s, r, it):
    text(s, it["title"], (r.x + 14, r.centery - 9), 14, anchor="midleft", maxw=r.w - 28)
    text(s, it["sub"], (r.x + 14, r.centery + 10), 12, T["muted"], anchor="midleft", maxw=r.w - 28)


class ExpectedEdit(Screen):
    def __init__(self, mgr, idx):
        super().__init__(mgr)
        self.idx = idx
        self.e = dict(expected(mgr)[idx]) if idx is not None else {"ip": "", "name": "", "mac": ""}
        self.title = "Modifica dispositivo" if idx is not None else "Nuovo dispositivo"

    def build(self):
        e, b = self.e, self.body
        items = [{"title": "Indirizzo IP", "value": e["ip"] or "tocca per inserirlo", "f": "ip"},
                 {"title": "Nome", "value": e["name"] or "es. POS cassa 2", "f": "name"},
                 {"title": "MAC", "value": e["mac"] or "facoltativo", "f": "mac"}]
        self.widgets = [ListView((b.x, b.y, b.w, 132), items, 44, render=_field,
                                 on_select=lambda it: self.edit(it["f"]))]
        bw = (b.w - 36) // 2
        if self.idx is not None:
            self.widgets += [Button((12, b.bottom - 50, bw, 42), "Elimina", self.delete, "danger"),
                             Button((24 + bw, b.bottom - 50, bw, 42), "Salva", self.save, "primary")]
        else:
            self.widgets.append(Button((12, b.bottom - 50, b.w - 24, 42), "Salva", self.save, "primary"))

    def edit(self, f):
        titles = {"ip": "Indirizzo IP", "name": "Nome del dispositivo", "mac": "MAC (es. 00:11:22:33:44:55)"}

        def done(v):
            v = v.strip()
            if f == "ip" and v and not nd.valid_ip(v):
                self.mgr.toast("Indirizzo non valido")
                return
            if f == "mac" and v and not norm_mac(v):
                self.mgr.toast("MAC non valido: servono 12 cifre esadecimali")
                return
            self.e[f] = norm_mac(v) if f == "mac" else v
            self.build()
        self.mgr.push(Keyboard(self.mgr, titles[f], done, initial=self.e[f], layout="abc" if f == "name" else "123"))

    def save(self):
        if not nd.valid_ip(self.e["ip"]):
            self.mgr.toast("Inserisci l'indirizzo IP")
            return
        lst = expected(self.mgr)
        if self.idx is None:
            lst.append(self.e)
        else:
            lst[self.idx] = self.e
        lst.sort(key=lambda x: ipaddress.IPv4Address(x["ip"]))
        self.mgr.ctx.save_config()
        self.mgr.pop()

    def delete(self):
        def do():
            del expected(self.mgr)[self.idx]
            self.mgr.ctx.save_config()
            self.mgr.pop()
        self.mgr.confirm("Eliminare il dispositivo?", self.e["ip"], "Elimina", do, True)


def _field(s, r, it):
    text(s, it["title"], (r.x + 14, r.centery), 13, T["muted"], anchor="midleft")
    text(s, it["value"], (r.right - 14, r.centery), 15, anchor="midright", maxw=r.w // 2 + 20)
