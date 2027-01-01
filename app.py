import base64
import binascii
import io
import json
import logging
import os
import random
import secrets
import math
import numpy as np
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import cv2
from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageDraw
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import engine
from accounts import (
    decrypt_private_value,
    email_lookup,
    encrypt_private_value,
    hash_password,
    normalize_email,
    normalize_username,
    token_hash,
    username_lookup,
    verify_password,
)
from database import connection
import pyembroidery


VERSION = "1.2.0"
app = FastAPI(title="Matriz Mágica - Engine PES", version=VERSION)
MAX_PIXELS = 16_000_000
MAX_UPLOAD_BYTES = 12 * 1024 * 1024
AUTH_COOKIE = "matriz_magica_session"
SESSION_LIFETIME = timedelta(days=7)
LOGIN_ATTEMPTS = {}
SIGNUP_ATTEMPTS = {}
AI_ATTEMPTS = {}
_DUMMY_PASSWORD_HASH = "$scrypt$16384$8$1$MDEyMzQ1Njc4OWFiY2RlZg$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
LOGGER = logging.getLogger(__name__)


@app.get("/")
def home():
    return FileResponse("index.html")


@app.get("/account")
def account_page():
    return FileResponse("account.html")


@app.get("/admin")
def admin_page():
    return FileResponse("admin.html")


@app.get("/privacy")
def privacy_page():
    return FileResponse("privacy.html")


@app.get("/health")
def health():
    return {"ok": True, "app": "Matriz Mágica", "version": VERSION}


@app.get("/manifest.webmanifest")
def web_manifest():
    return FileResponse("manifest.webmanifest", media_type="application/manifest+json")


@app.get("/service-worker.js")
def service_worker():
    return FileResponse("service-worker.js", media_type="application/javascript")


@app.get("/assets/logo-matriz-magica.png")
def brand_logo():
    return FileResponse("assets/logo-matriz-magica.png", media_type="image/png")


@app.get("/assets/{asset_name}")
def decoration_asset(asset_name: str):
    allowed = {
        "matriz-magica-theme-banner.jpg",
        "embroidery-needle.png",
        "embroidery-hoop.png",
        "embroidery-spool.png",
        "stitch-bear.svg",
        "stitch-rabbit.svg",
        "stitch-cat.svg",
        "stitch-bear.png",
        "stitch-rabbit.png",
        "stitch-cat.png",
        "pwa-icon-192.png",
        "pwa-icon-512.png",
        "loading-character.png",
    }
    if asset_name not in allowed:
        raise HTTPException(404, "Imagem decorativa não encontrada.")
    if asset_name.endswith(".svg"):
        media_type = "image/svg+xml"
    elif asset_name.endswith(".jpg"):
        media_type = "image/jpeg"
    else:
        media_type = "image/png"
    return FileResponse(f"assets/{asset_name}", media_type=media_type)
def _client_ip(request):
    return request.client.host if request.client else "unknown"


def _rate_limit(store, key, maximum, period):
    now = datetime.now(timezone.utc)
    attempts = [attempt for attempt in store.get(key, []) if now - attempt < period]
    if len(attempts) >= maximum:
        raise HTTPException(429, "Muitas tentativas. Aguarde e tente novamente.")
    if len(store) >= 5000:
        for old_key, old_attempts in list(store.items()):
            active = [attempt for attempt in old_attempts if now - attempt < period]
            if active:
                store[old_key] = active
            else:
                store.pop(old_key, None)
        if len(store) >= 5000:
            oldest_key = min(store, key=lambda item: store[item][0])
            store.pop(oldest_key, None)
    store[key] = attempts + [now]


def _get_token(request):
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return request.cookies.get(AUTH_COOKIE)


def _get_session(request):
    token = _get_token(request)
    if not token:
        return None
    with connection() as db:
        result = db.execute(
            text(
                "SELECT token_hash, user_id, is_admin, expires_at, revoked_at "
                "FROM auth_sessions WHERE token_hash = :token_hash"
            ),
            {"token_hash": token_hash(token)},
        ).mappings().first()
    if not result or result["revoked_at"]:
        return None
    expires_at = result["expires_at"]
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        return None
    return result


def _require_user(request):
    session = _get_session(request)
    if not session or session["is_admin"] or not session["user_id"]:
        raise HTTPException(401, "Entre na sua conta para acessar esse recurso.")
    with connection() as db:
        user = db.execute(
            text("SELECT id, username_encrypted, email_encrypted FROM users WHERE id = :user_id"),
            {"user_id": session["user_id"]},
        ).mappings().first()
    if not user:
        raise HTTPException(401, "A conta não está disponível. Entre novamente.")
    return user


def _require_admin(request):
    session = _get_session(request)
    if not session or not session["is_admin"]:
        raise HTTPException(401, "Acesso administrativo necessário.")


def _create_session(user_id=None, is_admin=False):
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + SESSION_LIFETIME
    with connection() as db:
        db.execute(
            text(
                "INSERT INTO auth_sessions (token_hash, user_id, is_admin, expires_at) "
                "VALUES (:token_hash, :user_id, :is_admin, :expires_at)"
            ),
            {
                "token_hash": token_hash(token),
                "user_id": user_id,
                "is_admin": is_admin,
                "expires_at": expires_at,
            },
        )
    return token


def _ensure_admin_user():
    configured_username = os.getenv("ADMIN_USERNAME", "")
    password_hash = os.getenv("ADMIN_PASSWORD_HASH", "")
    if not configured_username or not password_hash:
        return
    try:
        username = normalize_username(configured_username)
    except ValueError as exc:
        raise RuntimeError("ADMIN_USERNAME inválido.") from exc
    lookup = username_lookup(username)
    with connection() as db:
        existing = db.execute(
            text("SELECT id FROM users WHERE username_lookup = :lookup"),
            {"lookup": lookup},
        ).mappings().first()
        if existing:
            db.execute(
                text(
                    "UPDATE users SET username_encrypted = :encrypted, password_hash = :password_hash, "
                    "is_admin = TRUE WHERE id = :id"
                ),
                {
                    "encrypted": encrypt_private_value(username),
                    "password_hash": password_hash,
                    "id": existing["id"],
                },
            )
        else:
            db.execute(
                text(
                    "INSERT INTO users (username_lookup, username_encrypted, password_hash, is_admin, created_at) "
                    "VALUES (:lookup, :encrypted, :password_hash, TRUE, :created_at)"
                ),
                {
                    "lookup": lookup,
                    "encrypted": encrypt_private_value(username),
                    "password_hash": password_hash,
                    "created_at": datetime.now(timezone.utc),
                },
            )


def _set_session_cookie(response, token):
    response.set_cookie(
        AUTH_COOKIE,
        token,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=os.getenv("APP_ENV") == "production",
        samesite="lax",
        path="/",
    )


@app.post("/api/auth/register")
def register_account(payload: dict, request: Request):
    _rate_limit(SIGNUP_ATTEMPTS, f"signup:{_client_ip(request)}", 10, timedelta(hours=1))
    username_value = payload.get("username")
    password = payload.get("password")
    email_value = payload.get("email", "")
    if not isinstance(username_value, str) or not isinstance(password, str):
        raise HTTPException(400, "Informe usuário e senha.")
    if not isinstance(email_value, str):
        raise HTTPException(400, "O e-mail deve ser texto ou ficar vazio.")
    try:
        username = normalize_username(username_value)
        email = normalize_email(email_value) if email_value.strip() else None
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not 12 <= len(password) <= 128:
        raise HTTPException(400, "A senha precisa ter entre 12 e 128 caracteres.")

    user_key = username_lookup(username)
    email_key = email_lookup(email) if email else None
    with connection() as db:
        try:
            db.execute(
                text(
                    "INSERT INTO users (username_lookup, username_encrypted, email_lookup, email_encrypted, password_hash, created_at) "
                    "VALUES (:username_lookup, :username_encrypted, :email_lookup, :email_encrypted, :password_hash, :created_at)"
                ),
                {
                    "username_lookup": user_key,
                    "username_encrypted": encrypt_private_value(username),
                    "email_lookup": email_key,
                    "email_encrypted": encrypt_private_value(email) if email else None,
                    "password_hash": hash_password(password),
                    "created_at": datetime.now(timezone.utc),
                },
            )
        except IntegrityError as exc:
            if "unique" in str(exc).lower():
                raise HTTPException(409, "Esse usuário ou e-mail já está cadastrado.") from exc
            raise
    return {"ok": True, "message": "Conta criada. Entre para acessar seu histórico privado."}


@app.post("/api/auth/login")
def login_account(payload: dict, request: Request, response: Response):
    username_value = payload.get("username")
    password = payload.get("password")
    if not isinstance(username_value, str) or not isinstance(password, str) or len(password) > 128:
        raise HTTPException(400, "Informe usuário e senha.")
    try:
        username = normalize_username(username_value)
    except ValueError:
        username = "invalid-user"
    lookup = username_lookup(username)
    key = f"{lookup}:{_client_ip(request)}"
    _rate_limit(LOGIN_ATTEMPTS, f"login-ip:{_client_ip(request)}", 50, timedelta(minutes=15))
    _rate_limit(LOGIN_ATTEMPTS, key, 5, timedelta(minutes=15))
    with connection() as db:
        user = db.execute(
            text(
                "SELECT id, username_encrypted, password_hash, is_admin FROM users "
                "WHERE username_lookup = :username_lookup"
            ),
            {"username_lookup": lookup},
        ).mappings().first()
    if not user or not verify_password(password, user["password_hash"] if user else _DUMMY_PASSWORD_HASH):
        raise HTTPException(401, "Usuário ou senha inválidos.")
    LOGIN_ATTEMPTS.pop(key, None)
    token = _create_session(user_id=user["id"], is_admin=bool(user["is_admin"]))
    username = decrypt_private_value(user["username_encrypted"])
    if payload.get("client_type") == "mobile":
        return {
            "ok": True,
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": int(SESSION_LIFETIME.total_seconds()),
            "username": username,
        }
    _set_session_cookie(response, token)
    return {"ok": True, "username": username}


@app.post("/api/auth/logout")
def logout_account(request: Request, response: Response):
    token = _get_token(request)
    if token:
        with connection() as db:
            db.execute(
                text(
                    "UPDATE auth_sessions SET revoked_at = :revoked_at "
                    "WHERE token_hash = :token_hash AND revoked_at IS NULL"
                ),
                {"revoked_at": datetime.now(timezone.utc), "token_hash": token_hash(token)},
            )
    response.delete_cookie(
        AUTH_COOKIE,
        path="/",
        httponly=True,
        secure=os.getenv("APP_ENV") == "production",
        samesite="lax",
    )
    return {"ok": True}


@app.get("/api/auth/session")
def account_session(request: Request):
    session = _get_session(request)
    if not session or not session["user_id"]:
        return {"authenticated": False}
    with connection() as db:
        user = db.execute(
            text("SELECT username_encrypted, is_admin FROM users WHERE id = :user_id"),
            {"user_id": session["user_id"]},
        ).mappings().first()
    if not user:
        return {"authenticated": False}
    return {
        "authenticated": True,
        "username": decrypt_private_value(user["username_encrypted"]),
        "is_admin": bool(user["is_admin"]),
    }


@app.get("/api/auth/history")
def account_history(request: Request):
    user = _require_user(request)
    with connection() as db:
        rows = db.execute(
            text(
                "SELECT id, filename, width_cm, height_cm, colors, spacing_mm, created_at "
                "FROM generations WHERE user_id = :user_id ORDER BY id DESC LIMIT 100"
            ),
            {"user_id": user["id"]},
        ).mappings().all()
    return [dict(row) for row in rows]


@app.post("/api/admin/login")
def admin_login(payload: dict, request: Request, response: Response):
    username = payload.get("username")
    password = payload.get("password")
    configured_username = os.getenv("ADMIN_USERNAME", "admin")
    password_hash = os.getenv("ADMIN_PASSWORD_HASH", "")
    if not password_hash:
        raise HTTPException(503, "Configure ADMIN_PASSWORD_HASH no servidor.")
    if not isinstance(username, str) or not isinstance(password, str) or len(password) > 128:
        raise HTTPException(400, "Informe usuário e senha administrativos.")
    key = f"admin:{_client_ip(request)}"
    _rate_limit(LOGIN_ATTEMPTS, key, 5, timedelta(minutes=15))
    username_ok = secrets.compare_digest(username, configured_username)
    password_ok = verify_password(password, password_hash)
    if not username_ok or not password_ok:
        raise HTTPException(401, "Usuário ou senha administrativos inválidos.")
    LOGIN_ATTEMPTS.pop(key, None)
    token = _create_session(is_admin=True)
    _set_session_cookie(response, token)
    return {"ok": True}


@app.get("/api/admin/session")
def admin_session(request: Request):
    session = _get_session(request)
    return {"authenticated": bool(session and session["is_admin"])}


_ensure_admin_user()


def _local_embroidery_illustration(prompt):
    """Create a prompt-aware solid-color illustration when no OpenAI key is configured."""
    size = 1024
    seed = int.from_bytes(__import__("hashlib").sha256(prompt.encode()).digest()[:4], "big")
    rng = random.Random(seed)
    palette = [
        (244, 193, 55),
        (191, 62, 123),
        (82, 143, 201),
        (92, 168, 93),
        (122, 73, 177),
        (228, 112, 73),
        (46, 46, 84),
        (245, 245, 238),
    ]
    image = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    cx, cy = size // 2, size // 2

    text = prompt.lower()
    if any(word in text for word in ("sapo", "frog", "anfibio", "anfíbio")):
        green = (92, 154, 74)
        green_dark = (48, 112, 58)
        cream = (248, 218, 156)
        draw.ellipse((cx - 330, cy - 250, cx + 330, cy + 300),
                     fill=green, outline=(48, 75, 54), width=22)
        draw.ellipse((cx - 280, cy - 390, cx - 45, cy - 165),
                     fill=green, outline=(48, 75, 54), width=18)
        draw.ellipse((cx + 45, cy - 390, cx + 280, cy - 165),
                     fill=green, outline=(48, 75, 54), width=18)
        draw.ellipse((cx - 210, cy - 310, cx - 85, cy - 185),
                     fill=(255, 255, 255), outline=(48, 75, 54), width=14)
        draw.ellipse((cx + 85, cy - 310, cx + 210, cy - 185),
                     fill=(255, 255, 255), outline=(48, 75, 54), width=14)
        draw.ellipse((cx - 170, cy - 270, cx - 125, cy - 225),
                     fill=(45, 45, 55))
        draw.ellipse((cx + 125, cy - 270, cx + 170, cy - 225),
                     fill=(45, 45, 55))
        draw.ellipse((cx - 230, cy - 55, cx + 230, cy + 245),
                     fill=cream, outline=(48, 75, 54), width=18)
        draw.arc((cx - 155, cy - 20, cx + 155, cy + 155), 20, 160,
                 fill=(48, 75, 54), width=18)
        draw.line((cx - 115, cy + 60, cx - 55, cy + 85), fill=(48, 75, 54), width=12)
        draw.line((cx + 115, cy + 60, cx + 55, cy + 85), fill=(48, 75, 54), width=12)
        draw.ellipse((cx - 390, cy + 220, cx - 105, cy + 390),
                     fill=green_dark, outline=(48, 75, 54), width=16)
        draw.ellipse((cx + 105, cy + 220, cx + 390, cy + 390),
                     fill=green_dark, outline=(48, 75, 54), width=16)
    elif any(word in text for word in ("flor", "flower", "rosa", "girassol")):
        petals = 8
        for angle in range(0, 360, 360 // petals):
            import math
            rad = math.radians(angle)
            px = cx + int(math.cos(rad) * 210)
            py = cy + int(math.sin(rad) * 210)
            draw.ellipse((px - 115, py - 115, px + 115, py + 115),
                         fill=palette[1], outline=(62, 45, 78), width=12)
        draw.ellipse((cx - 155, cy - 155, cx + 155, cy + 155),
                     fill=palette[0], outline=(62, 45, 78), width=18)
    elif any(word in text for word in ("coracao", "coração", "heart", "amor")):
        s = 360
        left = (cx - s // 2, cy - 70, cx, cy + s // 2)
        right = (cx, cy - 70, cx + s // 2, cy + s // 2)
        draw.ellipse(left, fill=palette[1], outline=(62, 45, 78), width=18)
        draw.ellipse(right, fill=palette[1], outline=(62, 45, 78), width=18)
        draw.polygon([(cx - s // 2, cy), (cx, cy + s // 2), (cx + s // 2, cy)],
                     fill=palette[1], outline=(62, 45, 78))
    else:
        points = []
        for i in range(5):
            import math
            angle = math.radians(i * 72 - 90)
            radius = 340 if i % 2 == 0 else 155
            points.append((cx + int(math.cos(angle) * radius),
                           cy + int(math.sin(angle) * radius)))
        draw.polygon(points, fill=palette[rng.randint(1, 5)],
                     outline=(62, 45, 78))
        inner = 120
        draw.ellipse((cx - inner, cy - inner, cx + inner, cy + inner),
                     fill=palette[0], outline=(62, 45, 78), width=16)

    png = io.BytesIO()
    image.save(png, format="PNG")
    return _apply_embroidery_texture(png.getvalue())


def _normalize_generated_image(image_data):
    try:
        with Image.open(io.BytesIO(image_data)) as image:
            image.load()
            if image.width * image.height > MAX_PIXELS:
                raise RuntimeError("A IA retornou uma imagem com resolução não permitida.")
            png = io.BytesIO()
            image.convert("RGBA").save(png, format="PNG")
            return png.getvalue()
    except (OSError, ValueError) as exc:
        raise RuntimeError("O provedor retornou uma imagem inválida.") from exc


def _embroidery_prompt(prompt):
    return (
        "Create one clean, centered illustration for realistic machine embroidery. "
        "Use a plain white background, large connected color regions, up to 8 solid colors, "
        "no gradients, no text, no shadows, no tiny details, no extra border, no frame, "
        "no rectangular outline, no line around the outside edge of the image, and no "
        "decorative border around the subject. The subject should fill the frame naturally "
        "and be readable when stitched in a 10 cm hoop. Use dense satin-stitch texture, "
        "real embroidery thread sheen, visible stitch direction and realistic thread highlights. "
        "Do not draw a second outline around the whole image. "
        "Use the visual style of a full embroidered patch like the Discord reference: "
        "white background, bold dark embroidered outlines, solid color regions, clear readable "
        "silhouette, cartoon proportions, full subject, dense satin-stitch texture, visible thread "
        "sheen and raised thread highlights. Include text only when the user requests it. "
        "No wireframe, PES blueprint, stitch map, grid, technical diagram, 3D wireframe, "
        "transparent drawing, sketch or flat technical preview. "
        f"User request: {prompt}"
    )


def _apply_embroidery_texture(image_data):
    with Image.open(io.BytesIO(image_data)) as source:
        source.load()
        rgba = np.asarray(source.convert("RGBA"), dtype=np.float32)
    height, width = rgba.shape[:2]
    border = np.concatenate([
        rgba[0, :, :3],
        rgba[-1, :, :3],
        rgba[:, 0, :3],
        rgba[:, -1, :3],
    ])
    dark_border = np.mean(border, axis=1) < 45
    if dark_border.mean() > 0.35:
        dark = np.mean(rgba[..., :3], axis=2) < 48
        rgba[dark, :3] = 255
        rgba[dark, 3] = 255
    near_white = (
        (rgba[..., 0] > 235)
        & (rgba[..., 1] > 235)
        & (rgba[..., 2] > 235)
        & (rgba[..., 3] > 200)
    ).astype(np.uint8) * 255
    background = near_white.copy()
    for x in range(background.shape[1]):
        if background[0, x] == 255:
            flood_mask = np.zeros((background.shape[0] + 2, background.shape[1] + 2), np.uint8)
            cv2.floodFill(background, flood_mask, (x, 0), 2)
        if background[-1, x] == 255:
            flood_mask = np.zeros((background.shape[0] + 2, background.shape[1] + 2), np.uint8)
            cv2.floodFill(background, flood_mask, (x, background.shape[0] - 1), 2)
    for y in range(background.shape[0]):
        if background[y, 0] == 255:
            flood_mask = np.zeros((background.shape[0] + 2, background.shape[1] + 2), np.uint8)
            cv2.floodFill(background, flood_mask, (0, y), 2)
        if background[y, -1] == 255:
            flood_mask = np.zeros((background.shape[0] + 2, background.shape[1] + 2), np.uint8)
            cv2.floodFill(background, flood_mask, (background.shape[1] - 1, y), 2)
    rgba[background == 2, :3] = 255
    y, x = np.mgrid[0:height, 0:width]
    satin_line = ((x + y * 2) % 8 < 1.4) & ((x - y) % 14 < 4.8)
    satin_highlight = ((x + y * 2 + 1) % 8 < 0.8) & ((x - y) % 14 < 4.8)
    satin_shadow = ((x + y * 2 - 1) % 8 < 0.8) & ((x - y) % 14 < 4.8)
    satin = np.where(satin_line, 0.82, 0.94)
    sheen = np.where(satin_highlight, 24, 0)
    shadow = np.where(satin_shadow, -15, 0)
    rgb = rgba[..., :3]
    mask = np.max(rgb, axis=2) < 247
    texture = rgb * satin[..., None] + sheen[..., None] + shadow[..., None]
    texture = np.clip(texture, 0, 255)
    rgb[mask] = texture[mask]
    rgba[..., :3] = rgb
    output = io.BytesIO()
    Image.fromarray(rgba.astype(np.uint8), "RGBA").save(output, format="PNG")
    return output.getvalue()


def _convert_wireframe_to_satin(image_data):
    with Image.open(io.BytesIO(image_data)) as source:
        source.load()
        rgba = np.asarray(source.convert("RGBA"), dtype=np.uint8).copy()
    rgb = rgba[..., :3]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 35, 95)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    free = (edges == 0).astype(np.uint8) * 255
    outside_seed = free.copy()
    flood_mask = np.zeros((outside_seed.shape[0] + 2, outside_seed.shape[1] + 2), np.uint8)
    for x in range(outside_seed.shape[1]):
        if outside_seed[0, x] == 255:
            cv2.floodFill(outside_seed, flood_mask, (x, 0), 0)
        if outside_seed[-1, x] == 255:
            cv2.floodFill(outside_seed, flood_mask, (x, outside_seed.shape[0] - 1), 0)
    for y in range(outside_seed.shape[0]):
        if outside_seed[y, 0] == 255:
            cv2.floodFill(outside_seed, flood_mask, (0, y), 0)
        if outside_seed[y, -1] == 255:
            cv2.floodFill(outside_seed, flood_mask, (outside_seed.shape[1] - 1, y), 0)
    enclosed = (outside_seed == 255) & (edges == 0)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(enclosed.astype(np.uint8), connectivity=8)
    palette = np.array([
        [231, 65, 115], [45, 137, 188], [246, 194, 70],
        [122, 70, 176], [242, 119, 69], [70, 154, 91],
        [48, 46, 84], [244, 244, 238],
    ], dtype=np.uint8)
    region_index = 0
    for label in range(1, count):
        area = stats[label, cv2.CC_STAT_AREA]
        if area < 25:
            continue
        component = labels == label
        color = palette[region_index % len(palette)]
        region_index += 1
        rgb[component] = color
    rgba[..., :3] = rgb
    output = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(output, format="PNG")
    return output.getvalue()


def _request_image(request, provider_name):
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read(300).decode("utf-8", errors="replace")
        exc.close()
        raise RuntimeError(f"{provider_name} recusou a solicitação: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Não foi possível conectar ao {provider_name}.") from exc


def _huggingface_image(prompt):
    api_key = os.getenv("HUGGINGFACE_API_KEY")
    if not api_key:
        raise RuntimeError("HUGGINGFACE_API_KEY não configurada.")
    model = os.getenv(
        "HUGGINGFACE_IMAGE_MODEL",
        "stabilityai/stable-diffusion-xl-base-1.0",
    )
    body = json.dumps({"inputs": _embroidery_prompt(prompt)}).encode()
    request = urllib.request.Request(
        f"https://router.huggingface.co/hf-inference/models/{model}",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "image/png",
        },
        method="POST",
    )
    return _normalize_generated_image(_request_image(request, "Hugging Face"))


def _pollinations_image(prompt):
    prompt_path = urllib.parse.quote(_embroidery_prompt(prompt), safe="")
    seed = int.from_bytes(__import__("hashlib").sha256(prompt.encode()).digest()[:4], "big") % 2147483647
    reference_url = (
        "https://cdn.discordapp.com/attachments/1135711567070105701/"
        "1588606126759346269/image.png"
    )
    url = (
        f"https://image.pollinations.ai/prompt/{prompt_path}"
        f"?width=1024&height=1024&seed={seed}&nologo=true&enhance=false"
        f"&image={urllib.parse.quote(reference_url, safe='')}"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "Matriz-Magica/1.2"})
    return _normalize_generated_image(_request_image(request, "Pollinations"))


def _craiyon_image(prompt):
    body = json.dumps({
        "prompt": _embroidery_prompt(prompt),
        "token": None,
        "version": "c4ue22_a",
        "negative_prompt": "",
    }).encode()
    request = urllib.request.Request(
        "https://api.craiyon.com/v3",
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Matriz-Magica/1.2",
        },
        method="POST",
    )
    raw = _request_image(request, "Craiyon")
    try:
        result = json.loads(raw)
        encoded = result["images"][0]
        image_data = base64.b64decode(encoded, validate=True)
    except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, binascii.Error) as exc:
        raise RuntimeError("Craiyon retornou uma resposta inválida.") from exc
    return _normalize_generated_image(image_data)


def _stability_image(prompt):
    api_key = os.getenv("STABILITY_API_KEY")
    if not api_key:
        raise RuntimeError("STABILITY_API_KEY não configurada.")
    boundary = f"----matriz-magica-{secrets.token_hex(12)}"
    fields = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="prompt"\r\n\r\n'
        f"{_embroidery_prompt(prompt)}\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="output_format"\r\n\r\n'
        "png\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    request = urllib.request.Request(
        "https://api.stability.ai/v2beta/stable-image/generate/core",
        data=fields,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Accept": "image/*",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    return _normalize_generated_image(_request_image(request, "Stability AI"))


def _openai_image(prompt):
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY não configurada.")
    model = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-1")
    body = json.dumps({
        "model": model,
        "prompt": _embroidery_prompt(prompt),
        "size": "1024x1024",
        "quality": "medium",
        "n": 1,
    }).encode()
    request = urllib.request.Request(
        "https://api.openai.com/v1/images/generations",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    raw = _request_image(request, "OpenAI")
    try:
        result = json.loads(raw)
        image_item = result["data"][0]
        if image_item.get("b64_json"):
            image_data = base64.b64decode(image_item["b64_json"], validate=True)
        elif image_item.get("url"):
            with urllib.request.urlopen(image_item["url"], timeout=120) as image_response:
                image_data = image_response.read()
        else:
            raise KeyError("b64_json")
        return _normalize_generated_image(image_data)
    except (json.JSONDecodeError, KeyError, IndexError, OSError, TypeError, ValueError, binascii.Error) as exc:
        raise RuntimeError("OpenAI retornou uma resposta inválida.") from exc


def _generate_with_fallback(prompt):
    providers = [
        ("pollinations", _pollinations_image),
    ]
    failures = []
    for source, provider in providers:
        try:
            return provider(prompt), source, None
        except RuntimeError as exc:
            failures.append(f"{source}: {exc}")
            LOGGER.warning("Image provider %s failed: %s", source, exc)
    warning = "Pollinations falhou; uma ilustração local segura foi usada."
    LOGGER.warning("%s Failures: %s", warning, "; ".join(failures))
    local = _apply_embroidery_texture(_local_embroidery_illustration(prompt))
    return local, "local", warning


@app.post("/api/generate-image")
def generate_image(payload: dict, request: Request):
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not 5 <= len(prompt.strip()) <= 1000:
        raise HTTPException(400, "Descreva a imagem com 5 a 1000 caracteres.")
    _rate_limit(AI_ATTEMPTS, _client_ip(request), 5, timedelta(hours=1))
    image, source, warning = _generate_with_fallback(prompt.strip())
    if len(image) > MAX_UPLOAD_BYTES:
        raise HTTPException(502, "A imagem gerada excedeu o limite de tamanho.")
    return {
        "image": base64.b64encode(image).decode(),
        "content_type": "image/png",
        "source": source,
        "warning": warning,
    }


@app.post("/api/digitize")
def digitize(
    request: Request,
    image: UploadFile = File(...),
    width_cm: float = Form(10.0),
    height_cm: float = Form(10.0),
    colors: int = Form(7),
    row_spacing_mm: float = Form(0.40),
    outline: bool = Form(True),
    outline_color: str = Form(""),
    outline_width: str = Form("medium"),
    manual_strokes: str = Form(""),
    background_color: str = Form("#ffffff"),
):
    if not (0 <= width_cm <= 100 and 0 <= height_cm <= 100):
        raise HTTPException(400, "Use dimensões entre 0 e 100 cm.")
    width_cm = 10.0 if width_cm == 0 else width_cm
    height_cm = 10.0 if height_cm == 0 else height_cm
    if not 2 <= colors <= 16:
        raise HTTPException(400, "Escolha de 2 a 16 cores.")
    if not 0.30 <= row_spacing_mm <= 0.70:
        raise HTTPException(400, "Espaçamento fora do intervalo permitido.")
    raw = image.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Imagem muito grande. Limite: 12 MB.")
    try:
        img = Image.open(io.BytesIO(raw))
        if img.width * img.height > MAX_PIXELS:
            raise HTTPException(413, "A resolução da imagem é muito alta.")
        selected_outline = (
            outline_color
            if outline_color.startswith("#")
            and len(outline_color) == 7
            and all(char in "0123456789abcdefABCDEF" for char in outline_color[1:])
            else None
        )
        strokes = []
        if manual_strokes:
            try:
                parsed = json.loads(manual_strokes)
                if isinstance(parsed, list):
                    strokes = parsed
            except json.JSONDecodeError:
                strokes = []
        pattern = engine.digitize(
            img, width_cm, height_cm, colors, row_spacing_mm, outline,
            selected_outline, outline_width, strokes, background_color
        )
        out = io.BytesIO()
        pyembroidery.write_pes(pattern, out)
        pes_data = out.getvalue()
        session = _get_session(request)
        user_id = session["user_id"] if session and not session["is_admin"] else None
        if user_id is not None:
            with connection() as db:
                db.execute(
                        text(
                            "INSERT INTO generations (user_id, filename, width_cm, height_cm, colors, spacing_mm, created_at) "
                            "VALUES (:user_id, :filename, :width_cm, :height_cm, :colors, :spacing_mm, :created_at)"
                        ),
                        {
                            "user_id": user_id,
                            "filename": (image.filename or "desenho")[:255],
                            "width_cm": width_cm,
                            "height_cm": height_cm,
                            "colors": colors,
                            "spacing_mm": row_spacing_mm,
                            "created_at": datetime.now(timezone.utc),
                        },
                )
        return {
            "pes": base64.b64encode(pes_data).decode(),
            "preview": base64.b64encode(engine.render(pattern)).decode(),
            **engine.summary(pattern),
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception:
        raise HTTPException(422, "Não consegui processar essa imagem. Tente outra.")
