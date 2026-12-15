"""Caso 2: tester collegato alla presa a muro della stampante.

Fa i controlli del Tester rete (link, switch e VLAN, IP, gateway, DNS) e poi verifica la stampante e il print
server da quella presa. Se la stampante è scollegata il tester può prendere il suo IP e ascoltare le porte di
stampa, per vedere se il print server riesce davvero a raggiungere la presa."""
import time

from core import netdiag as nd
from core import printdiag as pd
from core.framework import Screen
from core.keyboard import Keyboard
from core.ui import T, Button, ListView, text, wrap

from apps.nettest.common import Detail, _ping_rows
from apps.nettest.diag import Diagnosis
from apps.nettest.ipconf import IpScreen

from .common import CheckList, PrintMenu, port_rows, prn_cfg, run_bg, state_rows

NAMES = {"link": "Cavo e link", "switch": "Switch e porta", "ip": "Indirizzo IP", "gw": "Gateway", "dns": "DNS",
         "prn": "Stampante", "srv": "Print server"}
SERVER_PORTS = [(445, "Condivisione (SMB)"), (135, "RPC di Windows"), (9100, "Stampa RAW"), (631, "IPP")]


class JackDiag(Diagnosis):
    order = ["link", "switch", "ip", "gw", "dns", "prn", "srv"]

    def __init__(self, on_change, get_cfg):
        self.get_cfg = get_cfg
        self.prn_online = False
        self.open_ports = None
        self.ipp = None
        self.model = ""
        self.mac = ""
        self.server_ip = None
        super().__init__(on_change)

    def steps(self):
        return (("ip", self._ip_extra), ("gw", self._check_gw), ("dns", self._check_dns),
                ("prn", self._check_printer), ("srv", self._check_server))

    @property
    def taken(self):
        """Il tester sta usando l'IP della stampante."""
        cfg = self.get_cfg()
        return bool(cfg.get("ip") and self.ipi and self.ipi.get("addr") == cfg["ip"])

    def _check_ip(self):
        # se c'è l'IP della stampante ma la presa non dà indirizzi, lo dice subito nella riga Stampante
        cfg = self.get_cfg()
        if cfg.get("ip"):
            self.set("prn", "wait", f"{cfg['ip']} · in attesa dell'indirizzo del tester (tocca per usare il suo)")
        return super()._check_ip()

    # ---------------------------------------------------------------- stampante
    def _check_printer(self):
        cfg = self.get_cfg()
        ip = cfg.get("ip")
        self.prn_online, self.open_ports, self.ipp, self.model, self.mac = False, None, None, "", ""
        if not ip:
            self.set("prn", "off", "Tocca per indicare l'IP della stampante")
            return
        ipi = self.ipi
        nb = self.listener.neighbor or {}
        prefix = int(cfg.get("prefix") or 24)
        rows = [("IP della stampante", f"{ip}/{prefix}"), ("Gateway della stampante", cfg.get("gw") or "—")]
        if nb.get("vlan"):
            rows.append(("VLAN della presa", str(nb["vlan"])))
        if self.taken:
            gw = self.get("gw")
            hints = ["Ora apri «Ascolta le porte»: dal print server prova la porta 9100 o manda una stampa alla coda"]
            st = "ok"
            if gw["st"] in ("warn", "fail", "off"):
                hints.insert(0, "Con l'IP della stampante il gateway non risponde: la presa è su una VLAN diversa o "
                                "la porta accetta solo il MAC della stampante (port security o NAC)")
                st = "warn"
            self.set("prn", st, f"Il tester usa l'IP della stampante {ip}", rows, hints)
            return
        self.set("prn", "run", f"Cerco {ip} sulla rete…")
        mac = nd.arp_duplicate(ip, wait=2.0)
        same = pd.in_subnet(ip, ipi["addr"], ipi["prefix"])
        rows.append(("Rete del tester", f"{ipi['addr']}/{ipi['prefix']}"))
        rows.append(("Stessa rete della stampante", "sì" if same else "no"))
        if mac:
            self.mac = mac
            v = nd.vendor(mac)
            rows.append(("MAC della stampante", mac + (f" ({v})" if v else "")))
        if not mac and same:
            self.set("prn", "warn", f"{ip} libero: stampante non collegata · tocca per usare il suo IP", rows,
                     ["La presa è nella rete della stampante ma la stampante non risponde (scollegata o spenta)",
                      "Tocca la riga per usare il suo IP sul tester e verificare che il print server raggiunga "
                      "la presa"])
            return
        self.set("prn", "run", f"Porte di {ip}…")
        p = nd.ping(ip, 3)
        res = pd.port_scan(ip)
        prow, open_, bad = port_rows(res)
        rows += _ping_rows(p) + prow
        if not open_ and not (p.get("recv")):
            hints = []
            if not same:
                hints.append(f"La presa è sulla rete {ipi['addr']}/{ipi['prefix']}, la stampante su {ip}/{prefix}: "
                             "probabilmente la presa è sulla VLAN sbagliata. Controlla la VLAN della porta sullo "
                             "switch")
                hints.append("Se la stampante è scollegata, tocca la riga per usare il suo IP sul tester")
            else:
                hints.append("La stampante risponde all'ARP ma non al ping né alle porte: firewall della stampante")
            self.set("prn", "fail", f"{ip} non raggiungibile da questa presa", rows, hints)
            return
        self.prn_online = True
        self.open_ports = open_
        hints = []
        if bad:
            hints.append("Porte senza risposta: " + ", ".join(str(b) for b in bad) +
                         ". Se sulla stampante sono attive, le blocca un firewall o una ACL tra la presa e la "
                         "stampante")
        if not same:
            hints.append("La stampante non è nella rete di questa presa: è collegata altrove e la raggiungi "
                         "tramite il "
                         "gateway")
        snmp = pd.printer_snmp(ip, cfg.get("community") or "public")
        ipp = pd.ipp_info(ip) if 631 in open_ else None
        self.ipp = ipp
        st2, summ2, srows, shints, model = state_rows(snmp, ipp)
        self.model = model
        st = "ok" if (9100 in open_ or 631 in open_) and not bad else "warn"
        if st2 != "ok" and st == "ok":
            st = "warn"
        summ = f"{ip} raggiungibile" + (f" · {model[:30]}" if model else "")
        self.set("prn", st, summ, rows + srows, hints + shints)

    # ------------------------------------------------------------- print server
    def _check_server(self):
        cfg = self.get_cfg()
        host = (cfg.get("server") or "").strip()
        self.server_ip = None
        if not host:
            self.set("srv", "off", "Tocca per indicare il print server")
            return
        self.set("srv", "run", f"Provo {host}…")
        if nd.valid_ip(host):
            ip, err = host, ""
        elif self.ipi.get("dns"):
            ip, err = nd.resolve(host, self.ipi["dns"])
        else:
            ip, err = cfg.get("server_ip"), "nessun DNS sulla presa"
        if not ip:
            self.set("srv", "fail", f"{host}: nome non risolto", [("Nome", host), ("Errore", err)],
                     ["Il DNS della presa non risolve il nome: inserisci l'IP del print server"])
            return
        if ip != host:
            cfg["server_ip"] = ip   # ricordato per quando il tester usa l'IP della stampante (senza DNS)
        self.server_ip = ip
        p = nd.ping(ip, 3)
        res = pd.port_scan(ip, SERVER_PORTS)
        prow, open_, bad = port_rows(res)
        rows = [("Indirizzo", ip)] + _ping_rows(p) + prow
        hints = []
        if 445 in open_:
            st, summ = "ok", f"{host} raggiungibile (SMB aperta)"
        elif open_:
            st, summ = "warn", f"{host} raggiungibile, SMB chiusa"
            hints.append("La porta 445 non risponde: i PC non potranno collegare le stampanti condivise da qui")
        else:
            st, summ = "fail", f"{host} non raggiungibile"
            hints.append("Nessuna porta del print server risponde da questa presa: firewall tra le VLAN o server "
                         "spento")
        if self.taken and st != "fail":
            hints.insert(0, "Il tester, con l'IP della stampante, raggiunge il print server")
        self.set("srv", st, summ, rows, hints)


class JackScreen(CheckList):
    title = "Presa della stampante"
    names = NAMES

    def __init__(self, mgr):
        super().__init__(mgr)
        self.diag = JackDiag(self.changed, lambda: prn_cfg(mgr)["jack"])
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
        self.widgets = [
            self._list(b),
            Button((a.right - 172, a.y + 6, 80, 28), "Report", self.do_report, size=13),
            Button((a.right - 84, a.y + 6, 76, 28), "Ripeti", self.repeat, size=13),
        ]

    def update(self, now):
        super().update(now)
        if self.diag.get("switch")["st"] == "run" and now >= self.next_tick:
            self.next_tick = now + 0.5
            self.mgr.dirty = True

    def tappable(self):
        return ("ip", "prn", "srv")

    def open_row(self, it):
        if it["key"] == "ip":
            self.mgr.push(IpScreen(self.mgr, self))
        elif it["key"] in ("prn", "srv"):
            self.mgr.push(PrinterSetup(self.mgr, self))
        else:
            super().open_row(it)

    def repeat(self):
        self.diag.listener.reset()
        self.diag.rerun.set()

    def do_report(self):
        cfg = prn_cfg(self.mgr)["jack"]
        nb = self.diag.listener.neighbor or {}
        label = " ".join(x for x in (nb.get("port_desc"), cfg.get("ip")) if x)[:40]
        self.report("Tester stampanti - presa a muro", label)

    def _record(self):
        cfg = prn_cfg(self.mgr)["jack"]
        nb = self.diag.listener.neighbor or {}
        ipi = self.diag.ipi or {}
        self.record("jack", cfg.get("ip"), self.diag.model, {
            "mac": self.diag.mac, "switch": nb.get("name") or nb.get("chassis") or "", "port": nb.get("port") or "",
            "vlan": nb.get("vlan"), "ip": f"{ipi['addr']}/{ipi['prefix']}" if ipi.get("addr") else "",
            "server": cfg.get("server") or ""})


class PrinterSetup(Screen):
    """Dati della stampante e del print server, azioni (usa il suo IP, ascolta le porte, stampa di prova)."""
    title = "Stampante e print server"

    def __init__(self, mgr, main):
        super().__init__(mgr)
        self.main = main

    @property
    def cfg(self):
        return prn_cfg(self.mgr)["jack"]

    def build(self):
        c, d = self.cfg, self.main.diag
        items = []
        if d.taken:
            items += [{"title": "Ascolta le porte della stampante", "subtitle": "Vedi chi prova a stampare su questa "
                       "presa", "act": self.listen, "chevron": True, "title_color": T["accent2"]},
                      {"title": "Torna alla configurazione di prima", "subtitle": "Il tester lascia l'IP della "
                       "stampante", "act": self.release, "chevron": True}]
        elif c.get("ip") and not d.prn_online:
            items.append({"title": "Usa l'IP della stampante sul tester", "subtitle": "Solo con la stampante "
                          "scollegata: prova la presa come se fosse lei", "act": self.take, "chevron": True,
                          "title_color": T["accent2"]})
        if d.prn_online:
            items.append({"title": "Stampa di prova", "subtitle": "La stampante risponde da questa presa",
                          "act": self.print_menu, "chevron": True, "title_color": T["accent2"]})
        items += [
            {"title": "IP della stampante", "subtitle": c.get("ip") or "non impostato", "act": lambda: self.edit("ip"),
             "chevron": True},
            {"title": "Subnet (bit della maschera)", "subtitle": str(c.get("prefix") or 24),
             "act": lambda: self.edit("prefix"), "chevron": True},
            {"title": "Gateway della stampante", "subtitle": c.get("gw") or "non impostato (serve per usare il suo IP)",
             "act": lambda: self.edit("gw"), "chevron": True},
            {"title": "Print server", "subtitle": c.get("server") or "non impostato (nome o IP)",
             "act": lambda: self.edit("server"), "chevron": True},
        ]
        for k in ("prn", "srv"):
            ck = d.get(k)
            if ck["rows"] or ck["hints"]:
                items.append({"title": f"Risultato: {NAMES[k]}", "subtitle": ck["sum"], "chevron": True,
                              "act": lambda k=k: self.detail(k)})
        recent = [r for r in prn_cfg(self.mgr)["recent"] if r.get("ip") != c.get("ip")]
        for r in recent[:6]:
            items.append({"title": f"Recente: {r['ip']}", "subtitle": " · ".join(
                x for x in (r.get("server"), f"gw {r['gw']}" if r.get("gw") else "") if x) or "—",
                "act": lambda r=r: self.load(r)})
        old = self.widgets[0].offset if self.widgets else 0
        lv = ListView(self.body, items, 46, on_select=lambda it: it["act"]())
        lv.offset = min(old, lv.max_offset())
        self.widgets = [lv]

    def detail(self, k):
        ck = self.main.diag.get(k)
        self.mgr.push(Detail(self.mgr, NAMES[k], ck["rows"], ck["hints"]))

    def _save(self):
        c = dict(self.cfg)
        rec = prn_cfg(self.mgr)["recent"]
        if c.get("ip"):
            rec[:] = [{k: c.get(k) for k in ("ip", "prefix", "gw", "server")}] + \
                     [r for r in rec if r.get("ip") != c["ip"]][:7]
        self.mgr.ctx.save_config()
        self.main.diag.rerun.set()

    def load(self, r):
        self.cfg.clear()
        self.cfg.update(r)
        self._save()
        self.build()

    def edit(self, field):
        titles = {"ip": "IP della stampante", "prefix": "Bit della maschera (24 = 255.255.255.0)",
                  "gw": "Gateway della stampante", "server": "Print server (nome o IP)"}

        def done(v):
            v = v.strip()
            if field in ("ip", "gw") and v and not nd.valid_ip(v):
                self.mgr.toast("Indirizzo non valido")
                return
            if field == "prefix":
                p = nd.parse_prefix(v)
                if not p:
                    self.mgr.toast("Maschera non valida")
                    return
                v = p
            if field == "ip" and v and v != self.cfg.get("ip") and not self.cfg.get("gw"):
                self.cfg["gw"] = v.rsplit(".", 1)[0] + ".1"   # proposta: si può correggere
            if field == "server":
                self.cfg.pop("server_ip", None)
            self.cfg[field] = v
            self._save()
            self.build()
        self.mgr.push(Keyboard(self.mgr, titles[field], done, initial=str(self.cfg.get(field) or ""), ok_label="OK",
                               layout="abc" if field == "server" else "123"))

    def take(self):
        c = self.cfg
        if not c.get("gw"):
            self.mgr.toast("Imposta prima il gateway della stampante")
            return
        dns = (self.main.diag.ipi or {}).get("dns") or []

        def job():
            if nd.carrier() and nd.arp_duplicate(c["ip"], wait=1.5):
                return False, f"{c['ip']} è usato da un altro dispositivo: la stampante è ancora collegata?"
            return pd.temp_ip_on(c["ip"], int(c.get("prefix") or 24), c["gw"], dns)

        def done(res):
            ok, msg = res
            self.mgr.toast(msg, 4)
            if ok:
                self.main.diag.rerun.set()
                self.mgr.pop()
        self.mgr.confirm("Usare l'IP della stampante?",
                         f"Il tester prende {c['ip']}. Fallo solo con la stampante scollegata, altrimenti ci sarà un "
                         "conflitto di indirizzi.", "Usa", lambda: self.mgr.run(job, done, "Configurazione rete…"))

    def release(self):
        def done(_):
            self.main.diag.rerun.set()
            self.mgr.pop()
        self.mgr.run(pd.temp_ip_off, done, "Ripristino della rete…")

    def listen(self):
        self.mgr.push(ListenScreen(self.mgr, self.cfg["ip"], self.main.diag.server_ip))

    def print_menu(self):
        d = self.main.diag
        self.mgr.push(PrintMenu(self.mgr, self.cfg["ip"], d.open_ports, d.ipp))


class ListenScreen(Screen):
    """Il tester risponde al posto della stampante e mostra chi si collega alle porte di stampa."""
    title = "Ascolta le porte"

    def __init__(self, mgr, ip, server_ip=None):
        super().__init__(mgr)
        self.ip, self.server_ip = ip, server_ip
        self.lst = None
        self.n_shown = -1
        self.started = time.time()
        self.next_tick = 0

    def enter(self):
        self.lst = pd.PortListener(self.ip, on_event=self._event).start()
        self.build()

    def _event(self):
        self.mgr.dirty = True

    def leave(self):
        if self not in self.mgr.stack and self.lst:
            self.lst.close()

    def update(self, now):
        if self.lst and len(self.lst.events) != self.n_shown:
            self.build()
            self.mgr.dirty = True
        if now >= self.next_tick:   # contatore dei secondi
            self.next_tick = now + 1
            self.mgr.dirty = True

    def build(self):
        b = self.body
        evs = list(self.lst.events) if self.lst else []
        self.n_shown = len(evs)
        items = []
        for t, src, port, txt in reversed(evs):
            who = "print server" if src == self.server_ip else src
            where = "ARP" if port == 0 else ("SNMP" if port == 161 else str(port))
            items.append({"title": f"{time.strftime('%H:%M:%S', time.localtime(t))} · {who} → {where}",
                          "subtitle": txt, "static": True,
                          "title_color": T["ok"] if "lavoro" in txt else None})
        self.widgets = [ListView((b.x, b.y + 74, b.w, b.h - 74), items, 42,
                                 empty_text="Ancora nessuna connessione")]

    def draw_content(self, s):
        b = self.body
        x = b.x + 14
        if self.lst and self.lst.errors:
            msg = "Non riesco ad ascoltare: " + "; ".join(self.lst.errors[:2])
            col = T["warn"]
        else:
            msg = (f"Il tester risponde come {self.ip} su 9100, 631, 515, 80 e SNMP. Dal print server o da un PC "
                   f"prova: Test-NetConnection {self.ip} -Port 9100, o manda una stampa alla coda. I lavori ricevuti "
                   "non vengono stampati.")
            col = T["muted"]
        for i, ln in enumerate(wrap(msg, 12, b.w - 28)[:4]):
            text(s, ln, (x, b.y + 6 + i * 16), 12, col)
        if self.lst:
            c = self.lst.counts
            secs = int(time.time() - self.started)
            summ = f"In ascolto da {secs // 60}:{secs % 60:02d} · 9100: {c.get(9100, 0)} · 631: {c.get(631, 0)} · " \
                   f"515: {c.get(515, 0)} · SNMP: {c.get(161, 0)}"
            text(s, summ, (x, b.y + 66), 12, T["accent2"], anchor="midleft", maxw=b.w - 28)
