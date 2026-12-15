"""Caso 1: tester collegato col cavo direttamente alla porta di rete della stampante.

Trova la stampante ascoltando il suo traffico (ARP, IP, DHCP, mDNS, LLDP), prende un IP nella stessa rete,
controlla porte e stato (SNMP, IPP) e manda la stampa di prova."""
import threading
import time

from core import netdiag as nd
from core import printdiag as pd
from core.framework import Screen
from core.keyboard import Keyboard
from core.ui import T, Button, ListView, text, wrap

from apps.nettest.diag import Diagnosis

from .common import CheckList, PrintMenu, port_rows, prn_cfg, run_bg, state_rows

SNIFF_SECS = 25
NAMES = {"link": "Cavo e link", "find": "Stampante", "own": "IP del tester", "ports": "Porte di stampa",
         "state": "Stato della stampante"}
DHCP_NET = ("192.168.250.1", "192.168.250.10", 24)   # tester, stampante, prefisso per il mini DHCP


class DirectDiag(Diagnosis):
    order = ["link", "find", "own", "ports", "state"]

    def __init__(self, on_change, community="public"):
        self.manual_ip = None
        self.peer = None
        self.printer_ip = None
        self.own_ip = None
        self.open_ports = set()
        self.ipp = None
        self.model = ""
        self.community = community
        self.found_at = None
        super().__init__(on_change)

    def _sequence(self):
        self.running = True
        try:
            for k in self.order:
                self.set(k, "wait", "")
            self.open_ports, self.ipp, self.model, self.own_ip = set(), None, "", None
            self._check_link()
            if not nd.carrier():
                return
            for key, step in (("find", self._find), ("own", self._own_ip), ("ports", self._ports),
                              ("state", self._state)):
                if self.stop.is_set() or self.rerun.is_set():
                    return
                self._safe(key, step)
                if self.get(key)["st"] == "fail" and key in ("find", "own"):
                    for k in self.order[self.order.index(key) + 1:]:
                        self.set(k, "off", "")
                    return
        finally:
            self.running = False
            if self.on_finished and self.li and self.li.get("carrier"):
                try:
                    self.on_finished()
                except Exception:  # noqa: BLE001
                    pass
            self.on_change()

    # -------------------------------------------------------------- ricerca
    def _find(self):
        if self.manual_ip:
            self.printer_ip = self.manual_ip
            self.set("find", "ok", f"{self.manual_ip} (inserito a mano)", [("IP della stampante", self.manual_ip)])
            return
        pd.temp_ip_off()   # un IP temporaneo rimasto da prima cambierebbe il traffico della stampante
        stop = threading.Event()
        t0 = time.time()

        def prog(t, total, peers):
            best = max(peers.values(), key=lambda p: p["frames"], default=None)
            seen = f" · {sum(p['frames'] for p in peers.values())} pacchetti" if peers else " · ancora niente"
            self.set("find", "run", f"In ascolto… {t}/{total} s{seen}")
            if best and best["ips"] and time.time() - t0 > 6:
                stop.set()   # IP visto: basta aspettare
            if self.stop.is_set() or self.rerun.is_set() or not nd.carrier():
                stop.set()

        peers = pd.sniff_peer(SNIFF_SECS, stop=stop, progress=prog)
        peer = peers[0] if peers else None
        self.peer = peer
        if not peer:
            self.printer_ip = None
            self.set("find", "fail", "Nessun traffico dalla stampante · tocca per l'IP", [],
                     ["Controlla che la stampante sia accesa e che la spia della porta di rete sia accesa",
                      "Alcune stampanti parlano solo quando le si interroga: stampa la pagina di configurazione "
                      "dal pannello, leggi l'IP e inseriscilo toccando questa riga"])
            return
        rows = [("MAC", peer["mac"] + (f" ({peer['vendor']})" if peer["vendor"] else ""))]
        ip = pd.best_ip(peer) or (peer["probes"][0] if peer["probes"] else None)
        hints = []
        if peer["ips"]:
            rows.append(("IP della stampante", ip))
            others = [x for x in peer["ips"] if x != ip]
            if others:
                rows.append(("Altri indirizzi", ", ".join(others[:4])))
        elif peer["probes"]:
            rows.append(("IP della stampante", f"{ip} (sta verificando che sia libero)"))
        for name in peer["mdns"][:2]:
            rows.append(("Nome annunciato (mDNS)", name))
        if peer["hostname"]:
            rows.append(("Nome (richiesta DHCP)", peer["hostname"]))
        if peer["vendor_class"]:
            rows.append(("Tipo (richiesta DHCP)", peer["vendor_class"]))
        lldp = peer["lldp"] or {}
        if lldp.get("name") or lldp.get("desc"):
            rows.append(("Nome LLDP", lldp.get("name") or lldp.get("desc")))
        if peer["dhcp"]:
            rows.append(("Richieste DHCP", f"{peer['dhcp']} (la stampante cerca un server DHCP)"))
        if len(peers) > 1:
            rows.append(("Altri dispositivi sul cavo", str(len(peers) - 1)))
            hints.append(f"Sul cavo parlano {len(peers)} dispositivi: forse sei su uno switch o sulla presa a muro. "
                         "In quel caso usa la modalità presa a muro")
        if lldp.get("port") and lldp.get("vlan"):
            hints.append("Arrivano annunci di uno switch (porta e VLAN): non è una stampante, usa la modalità presa "
                         "a muro")
        if not ip:
            self.printer_ip = None
            if peer["dhcp"]:
                self.set("find", "warn", "La stampante chiede un IP via DHCP · tocca per assegnarlo", rows,
                         hints + ["La stampante è impostata in DHCP e qui non c'è un server: tocca la riga per "
                                  "darle un indirizzo temporaneo"])
            else:
                self.set("find", "fail", "Traffico senza indirizzo IP · tocca per l'IP", rows,
                         hints + ["Inserisci l'IP letto dalla pagina di configurazione della stampante"])
            return
        self.printer_ip = ip
        if ip.startswith("169.254."):
            hints.append("La stampante ha un indirizzo automatico 169.254: è in DHCP e non ha trovato un server")
        self.set("find", "warn" if hints else "ok", ip + (f" · {peer['vendor']}" if peer["vendor"] else ""), rows,
                 hints)

    # ------------------------------------------------------------ IP del tester
    def _own_ip(self):
        ip = self.printer_ip
        prefix = pd.guess_prefix(ip)
        own = pd.pick_own_ip(ip, prefix)
        self.set("own", "run", f"Imposto {own}/{prefix}…")
        if nd.arp_duplicate(own, wait=1.0):
            own = pd.pick_own_ip(ip, prefix).rsplit(".", 1)[0] + ".231"
        ok, msg = pd.temp_ip_on(own, prefix)
        if not ok:
            self.set("own", "fail", msg, [("Indirizzo provato", f"{own}/{prefix}")])
            return
        self.own_ip = own
        self.set("own", "ok", f"{own}/{prefix} (temporaneo)",
                 [("Indirizzo", f"{own}/{prefix}"), ("Nota", "Torna alla configurazione di sempre uscendo dall'app")])

    # ------------------------------------------------------------------ porte
    def _ports(self):
        ip = self.printer_ip
        self.set("ports", "run", f"Ping e porte di {ip}…")
        p = nd.ping(ip, 3)
        res = pd.port_scan(ip)
        rows, open_, bad = port_rows(res)
        self.open_ports = open_
        rows.insert(0, ("Ping", f"{p['recv']}/{p['sent']} risposte" if p.get("sent") else p.get("error", "?")))
        hints = []
        if not open_:
            st, summ = "fail", "Nessuna porta di stampa aperta"
            hints.append("La stampante non accetta connessioni: controlla l'IP o se ha un firewall interno attivo")
        else:
            st = "ok" if 9100 in open_ or 631 in open_ else "warn"
            summ = " · ".join(f"{port} {'sì' if port in open_ else 'no'}" for port in (9100, 631, 515))
            if 9100 not in open_:
                hints.append("Porta 9100 chiusa: i driver che usano la stampa RAW non funzioneranno")
        if p.get("sent") and not p["recv"] and open_:
            hints.append("Non risponde al ping ma le porte sono aperte: ping disattivato sulla stampante")
        self.set("ports", st, summ, rows, hints)

    # ------------------------------------------------------------------ stato
    def _state(self):
        ip = self.printer_ip
        self.set("state", "run", "Lettura con SNMP e IPP…")
        snmp = pd.printer_snmp(ip, self.community)
        ipp = pd.ipp_info(ip) if 631 in self.open_ports else None
        self.ipp = ipp
        st, summ, rows, hints, model = state_rows(snmp, ipp)
        self.model = model
        self.set("state", st, summ, rows, hints)


class DirectScreen(CheckList):
    title = "Cavo alla stampante"
    names = NAMES
    row_h = 41   # cinque righe più il pulsante in basso senza scorrere

    def __init__(self, mgr):
        super().__init__(mgr)
        cfg = prn_cfg(mgr)
        self.diag = DirectDiag(self.changed, cfg["community"])
        self.diag.listener.start = lambda: self.diag.listener   # gli annunci dello switch qui non servono
        self.diag.on_finished = self._record

    def enter(self):
        self.build()
        self.diag.start()

    def leave(self):
        if self not in self.mgr.stack:
            self.diag.close()
            run_bg(pd.temp_ip_off)

    def build(self):
        a, b = self.area, self.body
        ready = bool(self.diag.printer_ip and self.diag.own_ip and not self.diag.running)
        self.widgets = [
            self._list((b.x, b.y, b.w, b.h - (50 if ready else 0))),
            Button((a.right - 172, a.y + 6, 80, 28), "Report", self.do_report, size=13),
            Button((a.right - 84, a.y + 6, 76, 28), "Ripeti", self.repeat, size=13),
        ]
        if ready:
            self.widgets.append(Button((12, b.bottom - 46, b.w - 24, 40), "Stampa di prova", self.print_menu,
                                       "primary"))
        self._ready = ready

    def update(self, now):
        super().update(now)
        ready = bool(self.diag.printer_ip and self.diag.own_ip and not self.diag.running)
        if ready != self._ready:
            self.build()
            self.mgr.dirty = True

    def tappable(self):
        return ("find",)

    def open_row(self, it):
        if it["key"] == "find":
            self.mgr.push(FindScreen(self.mgr, self))
            return
        super().open_row(it)

    def repeat(self):
        self.diag.rerun.set()

    def print_menu(self):
        self.mgr.push(PrintMenu(self.mgr, self.diag.printer_ip, self.diag.open_ports, self.diag.ipp))

    def do_report(self):
        d = self.diag
        self.report("Tester stampanti - cavo diretto", d.model[:40] if d.model else (d.printer_ip or ""))

    def _record(self):
        d = self.diag
        self.record("direct", d.printer_ip, d.model, {"mac": (d.peer or {}).get("mac", ""),
                                                      "ip": d.own_ip or ""})


class FindScreen(Screen):
    """Dettagli della ricerca, IP inserito a mano e mini server DHCP."""
    title = "Stampante"

    def __init__(self, mgr, main):
        super().__init__(mgr)
        self.main = main

    def build(self):
        d = self.main.diag
        c = d.get("find")
        items = [{"title": h, "subtitle": "", "static": True, "title_color": T["warn"]} for h in c["hints"][:2]]
        items += [{"title": k, "subtitle": v, "static": True} for k, v in c["rows"]]
        acts = [{"title": "Inserisci l'IP a mano", "subtitle": "Letto dalla pagina di configurazione della stampante",
                 "act": self.manual, "chevron": True}]
        if d.manual_ip:
            acts.append({"title": "Torna alla ricerca automatica", "subtitle": "Ascolta di nuovo il traffico",
                         "act": self.auto, "chevron": True})
        if d.peer and d.peer["dhcp"] and not d.printer_ip:
            acts.insert(0, {"title": "Dai un IP alla stampante (DHCP)",
                            "subtitle": f"Le assegna {DHCP_NET[1]} solo per questa prova", "act": self.dhcp,
                            "chevron": True})
        self.widgets = [ListView(self.body, acts + items, 46, on_select=lambda it: it["act"]())]

    def manual(self):
        def done(v):
            v = v.strip()
            if not nd.valid_ip(v):
                self.mgr.toast("Indirizzo non valido")
                return
            self.main.diag.manual_ip = v
            self.mgr.pop()
            self.main.diag.rerun.set()
        self.mgr.push(Keyboard(self.mgr, "IP della stampante", done, initial=self.main.diag.manual_ip or "",
                               ok_label="Usa", layout="123"))

    def auto(self):
        self.main.diag.manual_ip = None
        self.mgr.pop()
        self.main.diag.rerun.set()

    def dhcp(self):
        self.mgr.push(DhcpScreen(self.mgr, self.main))


class DhcpScreen(Screen):
    """Mini server DHCP: risponde solo al MAC della stampante trovata sul cavo."""
    title = "Dai un IP alla stampante"

    def __init__(self, mgr, main):
        super().__init__(mgr)
        self.main = main
        self.stop = threading.Event()
        self.state, self.res, self.t = "start", None, 0

    def enter(self):
        self.build()
        mac = self.main.diag.peer["mac"]
        srv, cli, prefix = DHCP_NET

        def prog(t, total, res):
            self.t, self.res = t, res
            self.mgr.dirty = True

        def job():
            self.state = "ip"
            self.mgr.dirty = True
            ok, msg = pd.temp_ip_on(srv, prefix)
            if not ok:
                self.state, self.err = "fail", msg
                self.mgr.dirty = True
                return
            self.state = "wait"
            r = pd.dhcp_serve(mac, cli, srv, prefix, 90, stop=self.stop, progress=prog)
            self.res = r
            self.state = "done" if r["ok"] else "fail"
            self.err = r["error"] or ("La stampante non ha chiesto l'indirizzo: spegnila e riaccendila, poi riprova"
                                      if not r["discover"] else "La stampante non ha confermato l'indirizzo")
            self.mgr.dirty = True
            if r["ok"]:
                time.sleep(3)   # tempo per la stampante di configurare l'indirizzo
                self.main.diag.manual_ip = cli
                self.main.diag.rerun.set()
        run_bg(job)

    def leave(self):
        if self not in self.mgr.stack:
            self.stop.set()

    def build(self):
        b = self.body
        self.widgets = [Button((12, b.bottom - 48, b.w - 24, 40), "Chiudi", self.mgr.pop)]

    def draw_content(self, s):
        b = self.body
        x = b.x + 16
        srv, cli, _ = DHCP_NET
        lines = {"start": "Preparazione…", "ip": f"Il tester prende l'indirizzo {srv}…",
                 "wait": f"In attesa della richiesta della stampante… {self.t} s",
                 "done": f"Fatto: la stampante ha preso {cli}",
                 "fail": getattr(self, "err", "Non riuscito")}
        col = {"done": T["ok"], "fail": T["warn"]}.get(self.state, T["text"])
        for i, ln in enumerate(wrap(lines[self.state], 15, b.w - 32)[:3]):
            text(s, ln, (x, b.y + 16 + i * 22), 15, col)
        r = self.res or {}
        if r.get("discover") or r.get("request"):
            text(s, f"Richieste ricevute: {r.get('discover', 0)} discover, {r.get('request', 0)} request",
                 (x, b.y + 90), 13, T["muted"])
        info = ("Il tester risponde solo al MAC della stampante trovata sul cavo, quindi non disturba altri "
                "dispositivi. L'indirizzo vale finché la stampante resta collegata al tester: non cambia la sua "
                "configurazione. Se la stampante non chiede subito un IP, spegnila e riaccendila.")
        for i, ln in enumerate(wrap(info, 12, b.w - 32)[:5]):
            text(s, ln, (x, b.y + 120 + i * 17), 12, T["muted"])
