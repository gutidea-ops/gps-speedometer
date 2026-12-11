#!/usr/bin/env python3
"""Sign an Android APK with APK Signature Scheme v2 (Android 7.0+), in plain Python.

Why this exists: the app's release key must stay private and this repo is public, so GitHub Actions
builds the app unsigned (workflow "Build Android app") and it's signed elsewhere with this script.
It follows the documented scheme (https://source.android.com/docs/security/features/apksigning/v2);
the result is checked with Android's own apksigner by the "Check Android app signature" workflow.

  sign_apk.py newkey KEY.p12                 new RSA-2048 key + self-signed certificate valid 30 years
  sign_apk.py sign IN.apk OUT.apk KEY.p12    IN must be the aligned, unsigned APK
  sign_apk.py fingerprint KEY.p12            SHA-256 of the certificate, for .well-known/assetlinks.json

The key's password comes from the APK_KEY_PASSWORD environment variable. KEY.p12 is a standard
PKCS#12 keystore (alias "gps-speedometer"), usable with keytool, apksigner or Gradle later.
Keep it and its password safe: Android only installs updates signed with the same key.
"""
import datetime
import hashlib
import os
import struct
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

RSA_PKCS1_SHA256 = 0x0103      # signature algorithm ID: RSASSA-PKCS1-v1_5 with SHA2-256
V2_BLOCK_ID = 0x7109871A       # APK Signature Scheme v2 block ID
MAGIC = b"APK Sig Block 42"
CHUNK = 1 << 20                # digests are over 1 MB chunks
ALIAS = b"gps-speedometer"


def u32(n):
    return struct.pack("<I", n)


def u64(n):
    return struct.pack("<Q", n)


def lp(b):
    """uint32 little-endian length prefix."""
    return u32(len(b)) + b


def find_eocd(data):
    """Offset of the ZIP End of Central Directory record (it may be followed by a comment)."""
    for i in range(len(data) - 22, max(-1, len(data) - 22 - 65536), -1):
        if data[i:i + 4] == b"PK\x05\x06":
            (comment_len,) = struct.unpack("<H", data[i + 20:i + 22])
            if i + 22 + comment_len == len(data):
                return i
    raise ValueError("not a ZIP file: no End of Central Directory record")


def chunked_sha256(sections):
    """Top-level digest: SHA-256 over the 1 MB chunk digests of all sections, in order."""
    chunk_digests = []
    for sec in sections:
        for off in range(0, len(sec), CHUNK):
            c = sec[off:off + CHUNK]
            chunk_digests.append(hashlib.sha256(b"\xa5" + u32(len(c)) + c).digest())
    return hashlib.sha256(b"\x5a" + u32(len(chunk_digests)) + b"".join(chunk_digests)).digest()


def load_key(path, password):
    key, cert, _ = pkcs12.load_key_and_certificates(open(path, "rb").read(), password.encode())
    if key is None or cert is None:
        raise ValueError(f"{path} has no private key and certificate")
    return key, cert


def sign(src, dst, key_path, password):
    data = open(src, "rb").read()
    e = find_eocd(data)
    cd_size, cd_off = struct.unpack("<II", data[e + 12:e + 20])
    if cd_off == 0xFFFFFFFF or cd_off + cd_size != e:
        raise ValueError("ZIP64, or data between the central directory and its end record: not supported")
    if data[cd_off - 16:cd_off] == MAGIC:
        raise ValueError("this APK is already signed: sign the unsigned one")
    entries, central_dir, eocd = data[:cd_off], data[cd_off:e], data[e:]
    key, cert = load_key(key_path, password)

    # Sections 1, 3 and 4 are digested. The end record's central directory offset already equals
    # where the signing block will start (cd_off), which is what the scheme requires.
    digest = chunked_sha256([entries, central_dir, eocd])
    cert_der = cert.public_bytes(serialization.Encoding.DER)
    signed_data = (lp(lp(u32(RSA_PKCS1_SHA256) + lp(digest)))   # digests
                   + lp(lp(cert_der))                            # certificates
                   + lp(b""))                                    # additional attributes
    signature = key.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
    public_key = key.public_key().public_bytes(serialization.Encoding.DER,
                                               serialization.PublicFormat.SubjectPublicKeyInfo)
    signer = lp(signed_data) + lp(lp(u32(RSA_PKCS1_SHA256) + lp(signature))) + lp(public_key)
    value = lp(lp(signer))
    pair = u64(4 + len(value)) + u32(V2_BLOCK_ID) + value
    size = len(pair) + 8 + len(MAGIC)
    block = u64(size) + pair + u64(size) + MAGIC

    new_eocd = eocd[:16] + u32(cd_off + len(block)) + eocd[20:]
    with open(dst, "wb") as f:
        f.write(entries + block + central_dir + new_eocd)


def newkey(path, password):
    if os.path.exists(path):
        raise SystemExit(f"{path} already exists; not overwriting a signing key")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "GPS Speedometer"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "gutidea"),
                      x509.NameAttribute(NameOID.COUNTRY_NAME, "GB")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=365 * 30))
            .sign(key, hashes.SHA256()))
    blob = pkcs12.serialize_key_and_certificates(
        ALIAS, key, cert, None, serialization.BestAvailableEncryption(password.encode()))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(blob)


def fingerprint(key_path, password):
    _, cert = load_key(key_path, password)
    h = cert.fingerprint(hashes.SHA256()).hex().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def main(argv):
    password = os.environ.get("APK_KEY_PASSWORD")
    if len(argv) < 3 or not password:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "newkey":
        newkey(argv[2], password)
        print(fingerprint(argv[2], password))
    elif cmd == "sign" and len(argv) == 5:
        sign(argv[2], argv[3], argv[4], password)
        print(f"signed {argv[3]}")
    elif cmd == "fingerprint":
        print(fingerprint(argv[2], password))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
