"""Simuliertes ISM7 zum Testen ohne Hardware."""
import datetime as dt
import socket
import ssl
import struct
import tempfile
import threading
import xml.etree.ElementTree as ET

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from ism7mqtt import protocol

VALUES = {}          # InfoNumber -> 16 Bit
WRITES = []


def server_cert():
    key = rsa.generate_private_key(65537, 2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ism7.server")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


def respond(payload_type, body):
    if payload_type == 0x8:
        ok = ET.fromstring(body).findtext("password") == "secret"
        return 0x9, f'<direct-logon-response state="{"ok" if ok else "invalidCredentials"}"/>'.encode()
    if payload_type == 0xF:
        return 0xF, body
    req = ET.fromstring(body)
    res = ET.Element("tbres", bn=req.get("bn"), st="OK", gw="1")
    for t in req:
        write = t.tag == "iwr"
        if write:
            WRITES.append(dict(t.attrib))
            attrs = dict(t.attrib)
        else:
            value = VALUES.get(int(t.get("in")), 215)
            attrs = {"ba": t.get("ba"), "in": t.get("in"),
                     "dl": f"0x{value & 255:02X}", "dh": f"0x{value >> 8:02X}"}
        ET.SubElement(res, "iac" if write else "irs", attrs, st="OK")
    return 0x5, ET.tostring(res)


def serve(recv, send):
    decoder = protocol.FrameDecoder()
    while data := recv():
        for payload_type, body in decoder.feed(data):
            send(protocol.frame(*respond(payload_type, body)))


def start(legacy=False, port=0):
    cert, key = server_cert()
    listener = socket.create_server(("127.0.0.1", port))

    def handle(sock):
        try:
            if legacy:
                from tlslite import TLSConnection, HandshakeSettings, X509, X509CertChain
                from tlslite.utils.keyfactory import parsePEMKey
                c = X509()
                c.parse(cert.decode())
                s = HandshakeSettings()
                s.minVersion, s.maxVersion = (3, 0), (3, 0)
                s.cipherNames, s.macNames = ["rc4"], ["sha"]
                s.useExtendedMasterSecret = s.useEncryptThenMAC = False
                tls = TLSConnection(sock)
                tls.handshakeServer(certChain=X509CertChain([c]), reqCert=True,
                                    privateKey=parsePEMKey(key.decode(), private=True), settings=s)
                serve(lambda: bytes(tls.read(min=1)), tls.write)
            else:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                with tempfile.NamedTemporaryFile() as f:
                    f.write(cert + key)
                    f.flush()
                    ctx.load_cert_chain(f.name)
                ctx.maximum_version = ssl.TLSVersion.TLSv1_2
                ctx.set_ciphers("AES256-SHA256:@SECLEVEL=0")
                tls = ctx.wrap_socket(sock, server_side=True)
                serve(lambda: tls.recv(8192), tls.sendall)
        except Exception as e:          # u. a. Abbruch ohne close_notify
            print("fake ism7:", e)

    def accept():
        while True:
            threading.Thread(target=handle, args=(listener.accept()[0],), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return listener.getsockname()[1]
