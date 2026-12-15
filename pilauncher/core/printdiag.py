"""Diagnostica delle stampanti di rete: SNMP, IPP, stampa di prova (RAW 9100, IPP, LPR, ZPL), ricerca della
stampante collegata direttamente al tester, piccolo server DHCP, IP temporaneo e ascolto delle porte di stampa.

Tutto è scritto a mano con la libreria standard: i Pi aggiornati via OTA non ricevono pacchetti apt nuovi.
Le funzioni sono bloccanti: vanno chiamate da un thread. Richiedono root (il launcher gira come root).
"""
import ipaddress
import select
import socket
import struct
import threading
import time

from . import netdiag as nd
from .system import run

IFACE = nd.IFACE
NM_TEMP = "pilauncher-print"
PRINT_PORTS = [(9100, "Stampa RAW"), (631, "IPP"), (515, "LPD"), (80, "Pagina web"), (443, "Pagina web HTTPS")]


def _sock(kind, iface, timeout):
    s = socket.socket(socket.AF_INET, kind)
    if iface:
        try:
            s.setsockopt(socket.SOL_SOCKET, nd.SO_BINDTODEVICE, iface.encode() + b"\0")
        except OSError:
            pass
    s.settimeout(timeout)
    return s


# ======================================================================= SNMP
def _ber_len(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, val):
    return bytes([tag]) + _ber_len(len(val)) + val


def _ber_int(v):
    return _tlv(0x02, v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big", signed=True))


def _ber_oid(oid):
    parts = [int(x) for x in oid.strip(".").split(".")]
    out = bytearray([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        chunk = [p & 0x7F]
        p >>= 7
        while p:
            chunk.append(0x80 | (p & 0x7F))
            p >>= 7
        out += bytes(reversed(chunk))
    return _tlv(0x06, bytes(out))


def snmp_request(oids, community="public", version=1, req_id=1):
    """GetRequest. version 0 = SNMPv1, 1 = SNMPv2c."""
    vbs = b"".join(_tlv(0x30, _ber_oid(o) + b"\x05\x00") for o in oids)
    pdu = _tlv(0xA0, _ber_int(req_id) + _ber_int(0) + _ber_int(0) + _tlv(0x30, vbs))
    return _tlv(0x30, _ber_int(version) + _tlv(0x04, community.encode()) + pdu)


def _ber_read(data, off):
    tag = data[off]
    n = data[off + 1]
    off += 2
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(data[off:off + k], "big")
        off += k
    return tag, data[off:off + n], off + n


def _oid_str(b):
    parts = [b[0] // 40, b[0] % 40]
    v = 0
    for x in b[1:]:
        v = (v << 7) | (x & 0x7F)
        if not x & 0x80:
            parts.append(v)
            v = 0
    return ".".join(str(p) for p in parts)


def snmp_parse(data):
    """Risposta SNMP -> (request_id, error_status, {oid: valore}). Valore None = oggetto assente."""
    _, msg, _ = _ber_read(data, 0)
    _, _, off = _ber_read(msg, 0)            # versione
    _, _, off = _ber_read(msg, off)          # community
    tag, pdu, _ = _ber_read(msg, off)
    if tag != 0xA2:
        raise ValueError("non è una risposta SNMP")
    _, rid, off = _ber_read(pdu, 0)
    _, err, off = _ber_read(pdu, off)
    _, _, off = _ber_read(pdu, off)
    _, vbl, _ = _ber_read(pdu, off)
    out, o = {}, 0
    while o < len(vbl):
        _, vb, o = _ber_read(vbl, o)
        _, oid, k = _ber_read(vb, 0)
        vt, val, _ = _ber_read(vb, k)
        if vt == 0x02:
            v = int.from_bytes(val, "big", signed=True) if val else 0
        elif vt in (0x41, 0x42, 0x43, 0x46):
            v = int.from_bytes(val, "big") if val else 0
        elif vt == 0x04:
            v = val
        elif vt == 0x06:
            v = _oid_str(val)
        elif vt == 0x40:
            v = socket.inet_ntoa(val) if len(val) == 4 else val
        else:
            v = None   # NULL, noSuchObject, noSuchInstance, endOfMibView
        out[_oid_str(oid)] = v
    return int.from_bytes(rid, "big", signed=True), int.from_bytes(err, "big") if err else 0, out


def snmp_get(ip, oids, community="public", iface=IFACE, timeout=1.5, retries=1):
    """GET SNMPv2c; se non risponde riprova in v1 un OID alla volta. Ritorna {ok, version, values, error}."""
    s = _sock(socket.SOCK_DGRAM, iface, timeout)
    try:
        for version in (1, 0):
            vals = {}
            groups = [oids] if version == 1 else [[o] for o in oids]
            got_any = False
            for gi, group in enumerate(groups):
                rid = int(time.time() * 1000) % 0x7FFFFFFF + gi
                for _ in range(retries + 1):
                    try:
                        s.sendto(snmp_request(group, community, version, rid), (ip, 161))
                        while True:
                            data, _ = s.recvfrom(65535)
                            r, err, v = snmp_parse(data)
                            if r == rid:
                                break
                    except socket.timeout:
                        continue
                    except (ValueError, IndexError):
                        continue
                    got_any = True
                    if not err:
                        vals.update(v)
                    break
                if version == 0 and not got_any:
                    break   # niente in v1 al primo tentativo: SNMP spento o community sbagliata
            if got_any:
                return {"ok": True, "version": "v2c" if version == 1 else "v1", "values": vals, "error": ""}
        return {"ok": False, "version": None, "values": {}, "error": "Nessuna risposta SNMP"}
    except OSError as e:
        return {"ok": False, "version": None, "values": {}, "error": e.strerror or str(e)}
    finally:
        s.close()


OID = {
    "descr": "1.3.6.1.2.1.1.1.0", "name": "1.3.6.1.2.1.1.5.0", "location": "1.3.6.1.2.1.1.6.0",
    "model": "1.3.6.1.2.1.25.3.2.1.3.1", "dev_status": "1.3.6.1.2.1.25.3.2.1.5.1",
    "prn_status": "1.3.6.1.2.1.25.3.5.1.1.1", "errors": "1.3.6.1.2.1.25.3.5.1.2.1",
    "serial": "1.3.6.1.2.1.43.5.1.1.17.1", "pages": "1.3.6.1.2.1.43.10.2.1.4.1.1",
    "display": "1.3.6.1.2.1.43.16.5.1.2.1.1",
}
SUPPLY = ("1.3.6.1.2.1.43.11.1.1.6.1.{}", "1.3.6.1.2.1.43.11.1.1.8.1.{}", "1.3.6.1.2.1.43.11.1.1.9.1.{}")
PRN_STATUS = {1: "altro", 2: "sconosciuto", 3: "pronta", 4: "in stampa", 5: "in riscaldamento"}
DEV_STATUS = {1: "sconosciuto", 2: "in funzione", 3: "con avvisi", 4: "in prova", 5: "ferma"}
# hrPrinterDetectedErrorState: bit 0 = bit più alto del primo byte
ERR_BITS = ["carta in esaurimento", "carta esaurita", "toner in esaurimento", "toner esaurito", "sportello aperto",
            "carta inceppata", "offline", "richiede assistenza", "cassetto mancante", "vassoio di uscita mancante",
            "materiale di consumo mancante", "vassoio di uscita quasi pieno", "vassoio di uscita pieno",
            "cassetto vuoto", "manutenzione programmata scaduta"]


def _txt(v):
    if isinstance(v, bytes):
        v = v.split(b"\0")[0].decode("utf-8", "replace") if v else ""
    return str(v).strip() if v is not None else ""


def decode_errors(b):
    if not isinstance(b, bytes):
        return []
    out = []
    for i, name in enumerate(ERR_BITS):
        byte, bit = divmod(i, 8)
        if byte < len(b) and b[byte] & (0x80 >> bit):
            out.append(name)
    return out


def printer_snmp(ip, community="public", iface=IFACE):
    """Modello, stato, errori, contatore pagine e materiali di consumo. Ritorna {ok, error, ...}."""
    main = snmp_get(ip, list(OID.values()), community, iface)
    if not main["ok"]:
        return {"ok": False, "error": main["error"]}
    v = {k: main["values"].get(o) for k, o in OID.items()}
    supplies = []
    sup = snmp_get(ip, [t.format(i) for i in range(1, 9) for t in SUPPLY], community, iface, retries=0)
    for i in range(1, 9):
        d, mx, lv = (sup["values"].get(t.format(i)) for t in SUPPLY)
        if d is None:
            continue
        pct = None
        if isinstance(mx, int) and isinstance(lv, int) and mx > 0 and lv >= 0:
            pct = min(100, lv * 100 // mx)
        supplies.append({"name": _txt(d), "pct": pct, "level": lv})
    return {"ok": True, "error": "", "version": main["version"], "descr": _txt(v["descr"]), "name": _txt(v["name"]),
            "location": _txt(v["location"]), "model": _txt(v["model"]), "serial": _txt(v["serial"]),
            "pages": v["pages"] if isinstance(v["pages"], int) else None, "display": _txt(v["display"]),
            "status": PRN_STATUS.get(v["prn_status"], ""), "dev_status": DEV_STATUS.get(v["dev_status"], ""),
            "errors": decode_errors(v["errors"]), "supplies": supplies}


# ======================================================================== IPP
IPP_PATHS = ["/ipp/print", "/ipp", "/ipp/printer", "/printer", "/"]
IPP_STATE = {3: "pronta", 4: "in stampa", 5: "ferma"}
IPP_STATUS = {0x0000: "OK", 0x0001: "OK (attributi ignorati)", 0x0400: "richiesta non valida", 0x0401: "vietato",
              0x0402: "serve autenticazione", 0x0403: "non autorizzato", 0x040A: "formato del documento non supportato",
              0x0406: "stampante non trovata", 0x0500: "errore interno della stampante",
              0x0507: "la stampante non accetta lavori",
              0x0506: "stampante occupata", 0x0502: "servizio non disponibile"}


def _ipp_attr(tag, name, value):
    v = value.encode() if isinstance(value, str) else value
    return bytes([tag]) + struct.pack(">H", len(name)) + name.encode() + struct.pack(">H", len(v)) + v


def ipp_request(op, uri, extra=b"", req_id=1, job_attrs=b""):
    body = struct.pack(">BBHI", 1, 1, op, req_id) + b"\x01"
    body += _ipp_attr(0x47, "attributes-charset", "utf-8") + _ipp_attr(0x48, "attributes-natural-language", "it")
    body += _ipp_attr(0x45, "printer-uri", uri) + extra
    if job_attrs:
        body += b"\x02" + job_attrs
    return body + b"\x03"


def ipp_parse(data):
    """Risposta IPP -> (status, {nome: [valori]})."""
    status = struct.unpack(">H", data[2:4])[0]
    attrs, off, last = {}, 8, None
    while off < len(data):
        tag = data[off]
        off += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            continue
        nl = struct.unpack(">H", data[off:off + 2])[0]
        name = data[off + 2:off + 2 + nl].decode("utf-8", "replace")
        off += 2 + nl
        vl = struct.unpack(">H", data[off:off + 2])[0]
        raw = data[off + 2:off + 2 + vl]
        off += 2 + vl
        if tag in (0x21, 0x23) and len(raw) == 4:
            val = struct.unpack(">i", raw)[0]
        elif tag == 0x22:
            val = bool(raw and raw[0])
        elif tag >= 0x40:
            val = raw.decode("utf-8", "replace")
        else:
            val = raw
        if nl:
            last = name
            attrs.setdefault(name, []).append(val)
        elif last:
            attrs[last].append(val)
    return status, attrs


def _http_post(ip, port, path, body, iface, timeout, tls=False):
    """POST HTTP/1.1 minimale. Ritorna (codice HTTP, corpo)."""
    s = _sock(socket.SOCK_STREAM, iface, timeout)
    try:
        s.connect((ip, port))
        if tls:
            import ssl
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            s = ctx.wrap_socket(s, server_hostname=ip)
        head = (f"POST {path} HTTP/1.1\r\nHost: {ip}:{port}\r\nContent-Type: application/ipp\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
        s.sendall(head + body)
        buf = b""
        while True:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            if len(buf) > 4_000_000:
                break
    finally:
        s.close()
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", "replace").split("\r\n")
    try:
        code = int(lines[0].split()[1])
    except (IndexError, ValueError):
        raise OSError("risposta HTTP non valida") from None
    if any(ln.lower().startswith("transfer-encoding:") and "chunked" in ln.lower() for ln in lines[1:]):
        out, o = b"", 0
        while o < len(rest):
            ln, _, more = rest[o:].partition(b"\r\n")
            try:
                n = int(ln.split(b";")[0], 16)
            except ValueError:
                break
            if n == 0:
                break
            start = len(rest) - len(more)
            out += rest[start:start + n]
            o = start + n + 2
        rest = out
    return code, rest


IPP_WANT = ["printer-make-and-model", "printer-state", "printer-state-reasons", "printer-state-message",
            "document-format-supported", "printer-name", "printer-info", "printer-location", "marker-names",
            "marker-levels", "printer-uri-supported"]


def ipp_info(ip, port=631, iface=IFACE, timeout=4.0):
    """Get-Printer-Attributes sui percorsi più comuni. Ritorna {ok, path, status, attrs, error}."""
    extra = b"".join(_ipp_attr(0x44, "requested-attributes" if i == 0 else "", w) for i, w in enumerate(IPP_WANT))
    last_err = "Nessuna risposta IPP"
    for path in IPP_PATHS:
        uri = f"ipp://{ip}:{port}{path}"
        try:
            code, body = _http_post(ip, port, path, ipp_request(0x000B, uri, extra), iface, timeout)
        except OSError as e:
            return {"ok": False, "path": None, "status": None, "attrs": {}, "error": e.strerror or str(e)}
        if code != 200 or len(body) < 8:
            last_err = f"HTTP {code} su {path}"
            continue
        try:
            st, attrs = ipp_parse(body)
        except (struct.error, IndexError):
            last_err = "risposta IPP non valida"
            continue
        if st >= 0x0400:
            last_err = f"{IPP_STATUS.get(st, hex(st))} su {path}"
            continue
        return {"ok": True, "path": path, "status": st, "attrs": attrs, "error": ""}
    return {"ok": False, "path": None, "status": None, "attrs": {}, "error": last_err}


# ================================================================ stampa di prova
def test_lines(ip, method, host):
    when = time.strftime("%d/%m/%Y %H:%M:%S")
    return ["PAGINA DI PROVA - Tester stampanti", "", f"Data e ora:   {when}", f"Stampante:    {ip}",
            f"Inviata con:  {method}", f"Tester:       {host}", "",
            "Se leggi questa pagina la stampante riceve i lavori dalla rete e li stampa.", "",
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz 0123456789", "-" * 64]


def pcl_job(lines):
    """Testo semplice incapsulato in PJL/PCL: lo capisce quasi ogni laser da ufficio."""
    uel = b"\x1b%-12345X"
    body = "\r\n".join(lines).encode("ascii", "replace")
    return (uel + b'@PJL JOB NAME="Pagina di prova"\r\n@PJL ENTER LANGUAGE=PCL\r\n' + b"\x1bE" + body
            + b"\r\n\x0c\x1bE" + uel + b"@PJL EOJ\r\n" + uel)


def pdf_page(lines):
    """PDF di una pagina A4 con il testo in Helvetica (per IPP Everywhere)."""
    def esc(s):
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    ops = ["BT", "/F1 18 Tf", "56 780 Td", f"({esc(lines[0])}) Tj", "/F1 11 Tf", "0 -30 Td"]
    for ln in lines[1:]:
        ops += [f"({esc(ln)}) Tj", "0 -16 Td"]
    ops.append("ET")
    stream = "\n".join(ops).encode("cp1252", "replace")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def zpl_label(ip, host):
    """Etichetta ZPL di prova (stampanti Zebra e compatibili), circa 10 x 5 cm a 203 dpi."""
    when = time.strftime("%d/%m/%Y %H:%M")
    return (f"^XA^CI28^PW800^LL400"
            f"^FO20,20^GB760,360,4^FS"
            f"^FO50,50^A0N,48,48^FDEtichetta di prova^FS"
            f"^FO50,115^A0N,30,30^FD{when}^FS"
            f"^FO50,155^A0N,30,30^FDStampante {ip}^FS"
            f"^FO50,195^A0N,26,26^FDTester {host}^FS"
            f"^FO50,250^BY2^BCN,80,Y,N,N^FD{ip}^FS^XZ").encode()


def raw_send(ip, data, port=9100, iface=IFACE, timeout=8.0):
    """Invio su porta RAW (JetDirect). Ritorna {ok, ms, error}."""
    s = _sock(socket.SOCK_STREAM, iface, timeout)
    t0 = time.time()
    try:
        s.connect((ip, port))
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        try:
            s.recv(1024)   # alcune stampanti chiudono solo a lavoro ricevuto
        except (socket.timeout, OSError):
            pass
        return {"ok": True, "ms": (time.time() - t0) * 1000, "error": ""}
    except socket.timeout:
        return {"ok": False, "ms": None, "error": "Nessuna risposta (porta filtrata?)"}
    except ConnectionRefusedError:
        return {"ok": False, "ms": None, "error": "Porta 9100 chiusa sulla stampante"}
    except OSError as e:
        return {"ok": False, "ms": None, "error": e.strerror or str(e)}
    finally:
        s.close()


def ipp_print(ip, data, fmt="application/pdf", port=631, path="/ipp/print", iface=IFACE, timeout=15.0):
    """Print-Job IPP. Ritorna {ok, status, job_id, error}."""
    uri = f"ipp://{ip}:{port}{path}"
    extra = _ipp_attr(0x42, "requesting-user-name", "tester") + _ipp_attr(0x42, "job-name", "Pagina di prova")
    extra += _ipp_attr(0x49, "document-format", fmt)
    try:
        code, body = _http_post(ip, port, path, ipp_request(0x0002, uri, extra, 2) + data, iface, timeout)
    except OSError as e:
        return {"ok": False, "status": None, "job_id": None, "error": e.strerror or str(e)}
    if code != 200 or len(body) < 8:
        return {"ok": False, "status": None, "job_id": None, "error": f"HTTP {code}"}
    st, attrs = ipp_parse(body)
    job = (attrs.get("job-id") or [None])[0]
    if st >= 0x0400:
        return {"ok": False, "status": st, "job_id": None, "error": IPP_STATUS.get(st, f"errore IPP {st:#06x}")}
    return {"ok": True, "status": st, "job_id": job, "error": ""}


def lpr_print(ip, data, queue="lp", iface=IFACE, timeout=8.0, host="tester"):
    """Stampa con il protocollo LPD (RFC 1179). Ritorna {ok, error}."""
    s = _sock(socket.SOCK_STREAM, iface, timeout)
    for port in range(721, 732):   # alcune stampanti accettano solo porte di origine riservate
        try:
            s.bind(("", port))
            break
        except OSError:
            continue

    def ack(step):
        a = s.recv(1)
        if a != b"\0":
            raise OSError(f"la stampante rifiuta ({step}): coda '{queue}' inesistente?")
    try:
        s.connect((ip, 515))
        job = int(time.time()) % 1000
        ctrl = f"H{host}\nPtester\nJPagina di prova\nldfA{job:03d}{host}\nUdfA{job:03d}{host}\nNprova.txt\n".encode()
        s.sendall(b"\x02" + queue.encode() + b"\n")
        ack("coda")
        s.sendall(b"\x02%d cfA%03d%s\n" % (len(ctrl), job, host.encode()))
        ack("file di controllo")
        s.sendall(ctrl + b"\0")
        ack("file di controllo")
        s.sendall(b"\x03%d dfA%03d%s\n" % (len(data), job, host.encode()))
        ack("dati")
        s.sendall(data + b"\0")
        ack("dati")
        return {"ok": True, "error": ""}
    except socket.timeout:
        return {"ok": False, "error": "Nessuna risposta sulla porta 515"}
    except ConnectionRefusedError:
        return {"ok": False, "error": "Porta 515 chiusa sulla stampante"}
    except OSError as e:
        return {"ok": False, "error": e.strerror or str(e)}
    finally:
        s.close()


# ================================================== ricerca della stampante (cavo diretto)
def _mac(b):
    return ":".join(f"{x:02x}" for x in b)


def _dhcp_opts(b):
    """Opzioni DHCP -> {codice: bytes}."""
    out, i = {}, 0
    while i < len(b):
        c = b[i]
        if c == 255:
            break
        if c == 0:
            i += 1
            continue
        if i + 1 >= len(b):
            break
        n = b[i + 1]
        out[c] = b[i + 2:i + 2 + n]
        i += 2 + n
    return out


def _mdns_names(payload):
    """Nomi dei servizi annunciati in un pacchetto mDNS (risposte PTR e SRV)."""
    names = set()
    try:
        qd, an, ns, ar = struct.unpack(">4H", payload[4:12])
        off = 12
        for _ in range(qd):
            _, off = nd._read_name(payload, off)
            off += 4
        for _ in range(an + ns + ar):
            name, off = nd._read_name(payload, off)
            rtype, _, _, rdl = struct.unpack(">HHIH", payload[off:off + 10])
            off += 10
            if rtype == 12:
                target, _ = nd._read_name(payload, off)
                if "._ipp" in target or "._pdl-datastream" in target or "._printer" in target:
                    names.add(target.split("._")[0])
            elif rtype == 33 and ("._ipp" in name or "._pdl" in name or "._printer" in name):
                names.add(name.split("._")[0])
            off += rdl
    except (struct.error, IndexError, RecursionError):
        pass
    return names


def sniff_peer(secs=20, iface=IFACE, stop=None, progress=None):
    """Ascolto passivo della porta con il cavo collegato direttamente a un dispositivo (la stampante).

    Ritorna i dispositivi visti, dal più attivo: [{mac, vendor, ips, probes, dhcp, hostname, vendor_class,
    mdns, lldp, frames}]. 'probes' sono gli IP che il dispositivo controlla prima di usarli (sonde ARP),
    'dhcp' indica che sta chiedendo un indirizzo."""
    mine = bytes.fromhex((nd._sys("address", iface) or "00:00:00:00:00:00").replace(":", ""))
    peers = {}
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
    try:
        s.bind((iface, 0))
        s.settimeout(0.5)
        t_end = time.time() + secs
        while time.time() < t_end and not (stop and stop.is_set()):
            if progress:
                progress(secs - int(t_end - time.time()), secs, peers)
            try:
                f, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            if len(f) < 14 or addr[2] == socket.PACKET_OUTGOING or f[6:12] == mine:
                continue
            src = _mac(f[6:12])
            p = peers.setdefault(src, {"mac": src, "ips": {}, "probes": set(), "dhcp": 0, "hostname": "",
                                       "vendor_class": "", "mdns": set(), "lldp": None, "frames": 0})
            p["frames"] += 1
            et, off = struct.unpack(">H", f[12:14])[0], 14
            if et == 0x8100 and len(f) >= 18:
                et, off = struct.unpack(">H", f[16:18])[0], 18
            if et == 0x0806 and len(f) >= off + 28:
                a = f[off:off + 28]
                spa, tpa = socket.inet_ntoa(a[14:18]), socket.inet_ntoa(a[24:28])
                if spa == "0.0.0.0":
                    p["probes"].add(tpa)
                else:
                    p["ips"][spa] = p["ips"].get(spa, 0) + 1
            elif et == 0x0800 and len(f) >= off + 20:
                ip = f[off:]
                ihl = (ip[0] & 0x0F) * 4
                srcip = socket.inet_ntoa(ip[12:16])
                if srcip != "0.0.0.0":
                    p["ips"][srcip] = p["ips"].get(srcip, 0) + 1
                if ip[9] == 17 and len(ip) >= ihl + 8:
                    sport, dport = struct.unpack(">HH", ip[ihl:ihl + 4])
                    pl = ip[ihl + 8:]
                    if sport == 68 and dport == 67 and len(pl) > 240 and pl[236:240] == b"\x63\x82\x53\x63":
                        p["dhcp"] += 1
                        o = _dhcp_opts(pl[240:])
                        if o.get(12):
                            p["hostname"] = o[12].decode("ascii", "replace")
                        if o.get(60):
                            p["vendor_class"] = o[60].decode("ascii", "replace")
                    elif dport == 5353 or sport == 5353:
                        p["mdns"] |= _mdns_names(pl)
            else:
                res = nd.parse_frame(f)
                if res and res[0] in ("lldp", "cdp"):
                    p["lldp"] = res[1]
    finally:
        s.close()
    out = []
    for p in peers.values():
        if p["frames"] < 1:
            continue
        p["vendor"] = nd.vendor(p["mac"])
        p["probes"] = sorted(p["probes"] - set(p["ips"]))
        p["mdns"] = sorted(p["mdns"])
        lldp_ip = (p["lldp"] or {}).get("mgmt")
        if lldp_ip and nd.valid_ip(lldp_ip):
            p["ips"].setdefault(lldp_ip, 1)
        p["ips"] = {ip: n for ip, n in p["ips"].items() if not ip.startswith(("224.", "239.", "255."))}
        out.append(p)
    out.sort(key=lambda p: (bool(p["ips"]), p["frames"]), reverse=True)
    return out


def best_ip(peer):
    """IP più probabile della stampante: il più usato, escludendo il 169.254 se ce n'è un altro."""
    ips = sorted(peer["ips"], key=lambda ip: -peer["ips"][ip])
    real = [ip for ip in ips if not ip.startswith("169.254.")]
    return (real or ips or [None])[0]


def pick_own_ip(printer_ip, prefix):
    """Un indirizzo per il tester nella stessa rete della stampante, lontano dagli indirizzi tipici."""
    net = ipaddress.IPv4Network(f"{printer_ip}/{prefix}", strict=False)
    p = int(ipaddress.IPv4Address(printer_ip))
    hosts = net.num_addresses - 2
    for cand in (p + 77, p - 77, p + 1, p - 1, p + 2, p - 2):
        a = ipaddress.IPv4Address(cand % (1 << 32))
        if a in net and a not in (net.network_address, net.broadcast_address) and int(a) != p:
            return str(a)
    return str(net.network_address + max(1, hosts))


def guess_prefix(ip):
    if ip.startswith("169.254."):
        return 16
    return 24


# ============================================================ IP temporaneo (NetworkManager)
def temp_ip_on(addr, prefix, gw=None, dns=(), iface=IFACE, timeout=15):
    """Attiva un profilo temporaneo (non si riattiva da solo) con un IP fisso. Senza gw non tocca la rotta
    predefinita, così il Pi resta in rete col Wi-Fi.

    Non tocca il profilo del Tester rete: spegnendo questo profilo NetworkManager torna al solito."""
    rc, out, _ = run(["nmcli", "-t", "-f", "NAME", "connection", "show"], 5)
    if NM_TEMP not in out.splitlines():
        rc, out, err = run(["nmcli", "connection", "add", "type", "ethernet", "ifname", iface, "con-name", NM_TEMP,
                            "connection.autoconnect", "no"], 10)
        if rc != 0:
            return False, (err or out).strip()[:160]
    args = ["ipv4.method", "manual", "ipv4.addresses", f"{addr}/{prefix}", "ipv4.gateway", gw or "",
            "ipv4.never-default", "no" if gw else "yes", "ipv4.dns", " ".join(dns), "ipv4.dad-timeout", "2000",
            "ipv6.method", "ignore"]
    rc, out, err = run(["nmcli", "connection", "modify", NM_TEMP] + args, 10)
    if rc != 0:
        return False, (err or out).strip().replace("Error: ", "")[:160]
    rc, out, err = run(["nmcli", "--wait", str(timeout), "connection", "up", NM_TEMP], timeout + 10)
    if rc != 0:
        txt = (err or out).lower()
        if "dad" in txt or "ip configuration" in txt:
            return False, f"{addr} è già usato da un altro dispositivo"
        return False, (err or out).strip().replace("Error: ", "")[:160]
    return True, f"Il tester usa {addr}/{prefix}"


def temp_ip_active(iface=IFACE):
    rc, out, _ = run(["nmcli", "-t", "-f", "GENERAL.CONNECTION", "device", "show", iface], 5)
    return rc == 0 and out.strip().endswith(":" + NM_TEMP)


def temp_ip_off(iface=IFACE):
    """Spegne il profilo temporaneo e lascia che NetworkManager riattivi quello di sempre."""
    if not temp_ip_active(iface):
        return
    run(["nmcli", "connection", "down", NM_TEMP], 15)
    run(["nmcli", "--wait", "0", "device", "connect", iface], 10)


# ===================================================== mini server DHCP (solo cavo diretto)
def _dhcp_reply(req, kind, yiaddr, server, prefix, lease=3600):
    mask = socket.inet_aton(str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask))
    head = struct.pack(">BBBB", 2, 1, 6, 0) + req[4:8] + b"\0\0" + req[10:12] + bytes(4)
    head += socket.inet_aton(yiaddr) + socket.inet_aton(server) + bytes(4) + req[28:44] + bytes(192)
    opts = bytes([53, 1, kind, 54, 4]) + socket.inet_aton(server) + bytes([51, 4]) + struct.pack(">I", lease)
    opts += bytes([1, 4]) + mask + b"\xff"
    return head + b"\x63\x82\x53\x63" + opts


def dhcp_serve(client_mac, offer_ip, server_ip, prefix=24, secs=60, iface=IFACE, stop=None, progress=None):
    """Assegna offer_ip al solo client_mac (la stampante collegata col cavo). Il tester deve già avere server_ip.

    Risponde solo a quel MAC, così non disturba altri dispositivi se per errore si è su una rete vera.
    Ritorna {ok, discover, request, error}."""
    want = bytes.fromhex(client_mac.replace(":", ""))
    res = {"ok": False, "discover": 0, "request": 0, "error": ""}
    s = _sock(socket.SOCK_DGRAM, iface, 0.5)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.bind(("0.0.0.0", 67))
        t_end = time.time() + secs
        while time.time() < t_end and not (stop and stop.is_set()):
            if progress:
                progress(secs - int(t_end - time.time()), secs, res)
            try:
                req, _ = s.recvfrom(2048)
            except socket.timeout:
                continue
            if len(req) < 244 or req[0] != 1 or req[28:34] != want or req[236:240] != b"\x63\x82\x53\x63":
                continue
            o = _dhcp_opts(req[240:])
            mt = (o.get(53) or b"\0")[0]
            if mt == 1:
                res["discover"] += 1
                s.sendto(_dhcp_reply(req, 2, offer_ip, server_ip, prefix), ("255.255.255.255", 68))
            elif mt == 3:
                res["request"] += 1
                asked = o.get(50)
                srv = o.get(54)
                if srv and socket.inet_ntoa(srv) != server_ip:
                    continue
                if asked and socket.inet_ntoa(asked) != offer_ip:
                    s.sendto(_dhcp_reply(req, 6, "0.0.0.0", server_ip, prefix), ("255.255.255.255", 68))  # NAK
                    continue
                s.sendto(_dhcp_reply(req, 5, offer_ip, server_ip, prefix), ("255.255.255.255", 68))
                res["ok"] = True
                return res
    except OSError as e:
        res["error"] = e.strerror or str(e)
    finally:
        s.close()
    return res


# ============================================================ controllo delle porte
def port_scan(ip, ports=PRINT_PORTS, iface=IFACE, timeout=2.0):
    """[(porta, nome, esito tcp_check)] in parallelo."""
    out = [None] * len(ports)

    def one(i, port, name):
        out[i] = (port, name, nd.tcp_check(ip, port, iface=iface, timeout=timeout))
    ts = [threading.Thread(target=one, args=(i, p, n), daemon=True) for i, (p, n) in enumerate(ports)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout + 2)
    return [o for o in out if o]


def port_verdict(r):
    if r["ok"]:
        return "ok", f"aperta · {r['ms']:.0f} ms"
    if r["error"].startswith("Rifiutata"):
        return "warn", "chiusa (servizio spento)"
    if r["error"].startswith("Nessuna risposta"):
        return "fail", "nessuna risposta (filtrata?)"
    return "fail", r["error"]


def in_subnet(ip, addr, prefix):
    try:
        return ipaddress.IPv4Address(ip) in ipaddress.IPv4Network(f"{addr}/{prefix}", strict=False)
    except ValueError:
        return False


# ======================================================== ascolto delle porte di stampa
def detect_pdl(data):
    head = data[:4096]
    if b"ENTER LANGUAGE" in head:
        lang = head.split(b"ENTER LANGUAGE", 1)[1].lstrip(b" =")[:12].split(b"\r")[0].split(b"\n")[0]
        return "PJL + " + lang.decode("ascii", "replace").strip()
    for sig, name in ((b"%PDF", "PDF"), (b"%!PS", "PostScript"), (b"^XA", "ZPL"), (b"\x1bE", "PCL"),
                      (b"@PJL", "PJL"), (b"\x1b%-12345X", "PJL"), (b"RaS2", "PWG Raster"), (b"UNIRAST", "URF")):
        if sig in head[:256]:
            return name
    return "dati sconosciuti"


class PortListener:
    """Il tester fa finta di essere la stampante: ascolta 9100, 631, 515, 80 e SNMP sull'IP della stampante e
    registra chi si collega (print server, PC). Annota anche le richieste ARP per quell'indirizzo."""
    TCP = [9100, 631, 515, 80]

    def __init__(self, ip, iface=IFACE, on_event=None):
        self.ip, self.iface, self.on_event = ip, iface, on_event
        self.events = []          # [(t, src, porta, testo)]
        self.errors = []
        self.counts = {}
        self._stop = threading.Event()
        self._arp_seen = {}

    def _add(self, src, port, txt):
        self.events.append((time.time(), src, port, txt))
        self.counts[port] = self.counts.get(port, 0) + 1
        if self.on_event:
            self.on_event()

    def start(self):
        socks = {}
        for port in self.TCP:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((self.ip, port))
                s.listen(4)
                socks[s] = ("tcp", port)
            except OSError as e:
                self.errors.append(f"Porta {port}: {e.strerror or e}")
                s.close()
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            u.bind((self.ip, 161))
            socks[u] = ("udp", 161)
        except OSError as e:
            self.errors.append(f"SNMP 161: {e.strerror or e}")
            u.close()
        try:
            a = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806))
            a.bind((self.iface, 0))
            socks[a] = ("arp", 0)
        except OSError:
            pass
        self._socks = socks
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def _loop(self):
        while not self._stop.is_set():
            try:
                r, _, _ = select.select(list(self._socks), [], [], 0.5)
            except (OSError, ValueError):
                break
            for s in r:
                kind, port = self._socks[s]
                try:
                    if kind == "tcp":
                        c, (src, _) = s.accept()
                        threading.Thread(target=self._client, args=(c, src, port), daemon=True).start()
                    elif kind == "udp":
                        _, (src, _) = s.recvfrom(4096)
                        self._add(src, 161, "richiesta SNMP")
                    else:
                        f = s.recv(256)
                        a = f[14:42]
                        if len(a) == 28 and a[6:8] == b"\x00\x01" and socket.inet_ntoa(a[24:28]) == self.ip:
                            src = socket.inet_ntoa(a[14:18])
                            if src != "0.0.0.0" and time.time() - self._arp_seen.get(src, 0) > 60:
                                self._arp_seen[src] = time.time()
                                self._add(src, 0, "cerca la stampante (ARP)")
                except OSError:
                    continue

    def _client(self, c, src, port):
        c.settimeout(5)
        data = b""
        try:
            if port == 515:
                data = c.recv(512)
                c.sendall(b"\x01")   # rifiuta: il lavoro resta in coda sul print server
                q = data[1:].split(b"\n")[0].split(b" ")[0].decode("ascii", "replace") if data else ""
                self._add(src, port, f"lavoro LPD per la coda '{q}' (rifiutato)" if q else "connessione LPD")
                return
            if port in (631, 80):
                data = c.recv(4096)
                line = data.split(b"\r\n")[0].decode("latin-1", "replace")[:60]
                c.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                self._add(src, port, line or "connessione")
                return
            total, t0 = 0, time.time()
            while total < 50_000_000 and time.time() - t0 < 120:
                try:
                    chunk = c.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                if total < 4096:
                    data += chunk[:4096 - total]
                total += len(chunk)
            if total:
                self._add(src, port, f"lavoro di stampa {fmt_bytes(total)} ({detect_pdl(data)})")
            else:
                self._add(src, port, "connessione senza dati (controllo della porta)")
        except OSError:
            self._add(src, port, "connessione interrotta")
        finally:
            c.close()

    def close(self):
        self._stop.set()
        for s in list(getattr(self, "_socks", {})):
            try:
                s.close()
            except OSError:
                pass


def fmt_bytes(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    if n >= 1000:
        return f"{n / 1000:.0f} KB"
    return f"{n} byte"
