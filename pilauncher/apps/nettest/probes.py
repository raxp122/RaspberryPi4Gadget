"""Strumenti puntuali: prova di un sito (TCP + TLS) e del centralino (SIP OPTIONS)."""
import socket

from core import netdiag as nd
from core.keyboard import Keyboard

from .common import Detail, net_cfg


def _iface():
    """Porta Ethernet se c'è il cavo, altrimenti la rete predefinita del Pi (es. Wi-Fi)."""
    return nd.IFACE if nd.carrier() else None


def _resolve(host, main):
    """Nome -> IP con i DNS della porta; senza cavo usa il resolver del sistema."""
    dns = (main.diag.ipi or {}).get("dns") or []
    if nd.valid_ip(host):
        return host, ""
    if dns and _iface():
        return nd.resolve(host, dns)
    try:
        return socket.gethostbyname(host), ""
    except OSError as e:
        return None, e.strerror or str(e)


def _split(target, default_port):
    target = target.strip().replace("https://", "").replace("http://", "").replace("sip:", "").split("/")[0]
    if target.count(":") == 1:
        host, port = target.split(":")
        if port.isdigit():
            return host, int(port)
    return target, default_port


# ----------------------------------------------------------------- sito
def site_probe(mgr, main):
    def go(target):
        host, port = _split(target, 443)
        if not host:
            return
        net_cfg(mgr)["last_site"] = target.strip()
        mgr.ctx.save_config()

        def job():
            ip, err = _resolve(host, main)
            if not ip:
                return [("Nome", f"{host}: non risolto ({err})")], [f"Il DNS non risolve {host}"]
            rows = [("Indirizzo", ip), ("Rete usata", "Ethernet" if _iface() else "predefinita del Pi (Wi-Fi?)")]
            if port in nd.TLS_PORTS or port == 443:
                r = nd.tls_check(ip, port, host, iface=_iface())
                st, summ, hint = nd.tls_verdict(r, host)
                rows.append((f"Porta {port}", summ))
                if r["subject"] or r["issuer"]:
                    rows += [("Certificato per", r["subject"] or "—"), ("Emesso da", r["issuer"] or r["issuer_cn"] or "—")]
                if r["days"] is not None:
                    rows.append(("Scadenza", f"tra {r['days']} giorni"))
                if r["version"]:
                    rows.append(("Protocollo", r["version"]))
                return rows, [hint] if hint else []
            r = nd.tcp_check(ip, port, iface=_iface())
            rows.append((f"Porta {port}", f"aperta · {r['ms']:.0f} ms" if r["ok"] else r["error"]))
            return rows, ([] if r["ok"] else [f"{host}:{port} non raggiungibile: {r['error']}"])

        mgr.run(job, lambda res: mgr.push(Detail(mgr, f"{host}:{port}", res[0], res[1])), f"Prova di {host}…")
    mgr.push(Keyboard(mgr, "Sito o server (nome:porta, 443 se omessa)", go,
                      initial=net_cfg(mgr).get("last_site", ""), ok_label="Prova"))


# ------------------------------------------------------------ centralino
def sip_probe(mgr, main):
    def go(target):
        host, port = _split(target, 5060)
        if not host:
            return
        net_cfg(mgr)["sip_host"] = target.strip()
        mgr.ctx.save_config()

        def job():
            ip, err = _resolve(host, main)
            if not ip:
                return [("Nome", f"{host}: non risolto ({err})")], [f"Il DNS non risolve {host}"]
            rows, got = [("Indirizzo", f"{ip}:{port}")], []
            for i in range(3):
                r = nd.sip_options(ip, port, iface=_iface(), host=host)
                if r["ok"]:
                    got.append(r)
                    rows.append((f"OPTIONS {i + 1} (UDP)", f"{r['code']} {r['reason']} · {r['ms']:.0f} ms"))
                else:
                    rows.append((f"OPTIONS {i + 1} (UDP)", r["error"]))
            tcp = nd.tcp_check(ip, port, iface=_iface())
            rows.append((f"TCP {port}", "aperta" if tcp["ok"] else tcp["error"]))
            if got and got[0]["server"]:
                rows.append(("Centralino", got[0]["server"]))
            if got:
                hints = [f"Il centralino risponde ({got[0]['code']}): la rete funziona. Se il telefono non si registra, "
                         "controlla interno, password e configurazione del telefono"]
                if len(got) < 3:
                    hints.append(f"{3 - len(got)} richieste su 3 senza risposta: rete instabile")
            elif tcp["ok"]:
                hints = ["Nessuna risposta via UDP ma la porta TCP è aperta: UDP bloccato o SIP ALG del firewall"]
            else:
                hints = ["Il centralino non è raggiungibile da questa rete: firewall, VPN mancante o indirizzo errato. "
                         "Alcuni centralini ignorano le richieste da indirizzi sconosciuti"]
            return rows, hints

        mgr.run(job, lambda res: mgr.push(Detail(mgr, f"SIP {host}", res[0], res[1])), f"Interrogo {host}…")
    mgr.push(Keyboard(mgr, "Centralino (indirizzo o nome, :porta se non 5060)", go,
                      initial=net_cfg(mgr).get("sip_host", ""), ok_label="Prova"))
