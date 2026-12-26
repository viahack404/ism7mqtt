"""TLS-Verbindung zum ISM7 (Client-Zertifikat, veraltete Cipher)."""
import asyncio
import os
import ssl
import tempfile
from importlib import resources

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs12

SNI = "ism7.server"


def _client_pem():
    pfx = resources.files("ism7mqtt").joinpath("resources/client.pfx").read_bytes()
    key, cert, _ = pkcs12.load_key_and_certificates(pfx, None)
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM,
                              serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


def _context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE          # wie im Original: jedes Server-Zertifikat
    ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("AES256-SHA256:ECDHE-RSA-AES256-GCM-SHA384:"
                    "ECDHE-RSA-AES128-GCM-SHA256:ECDHE-RSA-AES256-SHA384:"
                    "ECDHE-RSA-AES128-SHA256:@SECLEVEL=0")
    cert, key = _client_pem()
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "client.pem")
        with open(path, "wb") as f:
            f.write(cert + key)
        ctx.load_cert_chain(path)
    return ctx


class StdConnection:
    """TLS 1.2 über das ssl-Modul."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    async def read(self):
        return await self.reader.read(8192)

    async def write(self, data):
        self.writer.write(data)
        await self.writer.drain()

    def close(self):
        self.writer.close()


class LegacyConnection:
    """SSLv3/RC4 für alte Firmware über tlslite-ng (reines Python)."""

    def __init__(self, sock, tls):
        self.sock, self.tls = sock, tls

    @classmethod
    def handshake(cls, host, port, timeout):
        import socket
        from tlslite import TLSConnection, HandshakeSettings, X509, X509CertChain
        from tlslite.utils.keyfactory import parsePEMKey

        cert_pem, key_pem = _client_pem()
        x509 = X509()
        x509.parse(cert_pem.decode())
        settings = HandshakeSettings()
        settings.minVersion, settings.maxVersion = (3, 0), (3, 3)
        settings.cipherNames = ["rc4", "aes256"]
        settings.macNames = ["sha", "md5", "sha256"]
        settings.keyExchangeNames = ["rsa"]
        settings.useExtendedMasterSecret = False    # in SSLv3 nicht definiert
        settings.useEncryptThenMAC = False
        sock = socket.create_connection((host, port), timeout)
        try:
            tls = TLSConnection(sock)
            tls.handshakeClientCert(X509CertChain([x509]),
                                    parsePEMKey(key_pem.decode(), private=True),
                                    settings=settings, serverName=SNI)
        except BaseException:
            sock.close()
            raise
        return cls(sock, tls)

    async def read(self):
        # tlslite liest nur ganze Records vom Socket, daher reicht "lesbar" als Signal
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        fd = self.sock.fileno()
        loop.add_reader(fd, lambda: ready.done() or ready.set_result(None))
        try:
            await ready
        finally:
            loop.remove_reader(fd)
        return bytes(self.tls.read(max=65536, min=1))

    async def write(self, data):
        self.tls.write(data)

    def close(self):
        self.sock.close()


async def connect(host, port, timeout, legacy=False):
    if legacy:
        return await asyncio.wait_for(
            asyncio.to_thread(LegacyConnection.handshake, host, port, timeout), timeout)
    return StdConnection(*await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=_context(), server_hostname=SNI), timeout))
