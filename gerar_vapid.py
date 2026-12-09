#!/usr/bin/env python3
"""Gera chaves para notificações Web Push; imprime valores para secret manager."""
import base64
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

private = ec.generate_private_key(ec.SECP256R1())
private_pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
public_raw = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
public = base64.urlsafe_b64encode(public_raw).rstrip(b"=").decode()
print("VAPID_PUBLIC_KEY=" + public)
key_path = Path(sys.argv[1] if len(sys.argv) > 1 else "/etc/vantagem/vapid-private.pem")
key_path.parent.mkdir(parents=True, exist_ok=True)
key_path.write_bytes(private_pem)
key_path.chmod(0o600)
print("VAPID_PUBLIC_KEY=" + public)
print("VAPID_PRIVATE_KEY=" + str(key_path))
