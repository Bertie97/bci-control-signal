"""Generate an encrypted device key and a PEM CSR in a new private directory."""

import argparse
import getpass
import os
import re
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def create_identity(directory: Path, name: str, password: bytes):
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{0,61}[a-zA-Z0-9]|[a-zA-Z]", name):
        raise ValueError("Choose a DNS label such as arm-01 or exo-01")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())
    encrypted = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.BestAvailableEncryption(password))
    directory.mkdir(mode=0o700)  # Refuse to overwrite an existing device identity.
    with os.fdopen(os.open(directory / "terminal.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(encrypted)
    (directory / "terminal.csr").write_bytes(csr.public_bytes(serialization.Encoding.PEM))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="Certificate DNS label")
    parser.add_argument("--out", required=True, type=Path, help="New directory on this terminal")
    args = parser.parse_args()
    password = getpass.getpass("New terminal key password: ")
    if not password or password != getpass.getpass("Confirm password: "):
        parser.exit(1, "A non-empty, matching password is required.\n")
    try:
        create_identity(args.out, args.name, password.encode("utf-8"))
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Send {args.out / 'terminal.csr'} to the issuer. Keep terminal.key on this device.")


if __name__ == "__main__":
    main()
