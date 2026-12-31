import base64
import hashlib
import hmac
import os
import re
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


def _load_secret():
    configured = os.getenv("APP_SECRET_KEY")
    if configured:
        secret = configured.encode("utf-8")
        if len(secret) < 32:
            raise RuntimeError("APP_SECRET_KEY precisa ter pelo menos 32 bytes.")
        return secret
    if os.getenv("APP_ENV") == "production":
        raise RuntimeError("Configure APP_SECRET_KEY antes de iniciar em produção.")

    secret_path = Path.home() / ".config" / "matriz-magica" / "app_secret_key"
    secret_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        descriptor = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        secret = secret_path.read_bytes()
    else:
        secret = secrets.token_bytes(48)
        with os.fdopen(descriptor, "wb") as secret_file:
            secret_file.write(secret)
    if len(secret) < 32:
        raise RuntimeError("A chave local APP_SECRET_KEY está inválida.")
    return secret


APP_SECRET = _load_secret()
EMAIL_CIPHER = Fernet(base64.urlsafe_b64encode(
    hmac.new(APP_SECRET, b"matriz-magica-email-encryption-v1", hashlib.sha256).digest()
))


def normalize_username(username):
    value = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,32}", value):
        raise ValueError("O usuário deve ter de 3 a 32 caracteres: letras, números, ponto, hífen ou sublinhado.")
    return value


def normalize_email(email):
    value = email.strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise ValueError("Informe um e-mail válido ou deixe o campo vazio.")
    return value


def _lookup(kind, value):
    return hmac.new(
        APP_SECRET,
        f"matriz-magica-{kind}-lookup-v1:{value}".encode(),
        hashlib.sha256,
    ).hexdigest()


def username_lookup(username):
    return _lookup("username", username)


def email_lookup(email):
    return _lookup("email", email)


def encrypt_private_value(value):
    return EMAIL_CIPHER.encrypt(value.encode()).decode()


def decrypt_private_value(encrypted):
    try:
        return EMAIL_CIPHER.decrypt(encrypted.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("Não foi possível descriptografar os dados da conta.") from exc


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    salt_text = base64.urlsafe_b64encode(salt).decode().rstrip("=")
    digest_text = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return f"$scrypt$16384$8$1${salt_text}${digest_text}"


def verify_password(password, encoded):
    try:
        _, algorithm, n_value, r_value, p_value, salt_text, digest_text = encoded.split("$")
        if algorithm != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        actual = hashlib.scrypt(
            password.encode(),
            salt=salt,
            n=int(n_value),
            r=int(r_value),
            p=int(p_value),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()
