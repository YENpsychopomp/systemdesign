"""AuthService：密碼雜湊、登入憑證、取得目前使用者（UC01；FR-01、FR-02；NFR-03）。

密碼用 PBKDF2-SHA256（20 萬次迭代、每人獨立 salt）雜湊後才存進資料庫，不存明文。
登入後發一組隨機 token 放在 HttpOnly cookie。
"""
import base64
import hashlib
import hmac
import re
import secrets

from fastapi import Cookie, HTTPException

from .. import config, db

COOKIE_NAME = "ms_session"
_ITER = 200_000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def hash_password(raw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", raw.encode(), salt, _ITER)
    return f"pbkdf2_sha256${_ITER}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(raw: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", raw.encode(), base64.b64decode(salt_b64), int(iters))
        return algo == "pbkdf2_sha256" and hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


def register(email: str, password: str, name: str = "") -> dict:
    email = email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(400, "電子郵件格式不正確")
    if len(password) < 8:
        raise HTTPException(400, "密碼至少要 8 個字元")
    if db.one("SELECT id FROM users WHERE email = ?", email):
        raise HTTPException(409, "這個電子郵件已經註冊過了")
    user = {
        "id": db.new_id(),
        "email": email,
        "name": name.strip()[:40] or email.split("@")[0],
        "password_hash": hash_password(password),
        "calendar_token": secrets.token_urlsafe(24),
        "created_at": db.now(),
    }
    db.insert("users", user)
    return user


def login(email: str, password: str) -> tuple[dict, str]:
    user = db.one("SELECT * FROM users WHERE email = ?", email.strip().lower())
    if not user or not verify_password(password, user["password_hash"]):
        raise HTTPException(401, "電子郵件或密碼錯誤")
    return user, issue_token(user["id"])


def issue_token(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    db.insert("sessions", {"token": token, "user_id": user_id, "expires_at": db.now() + config.SESSION_DAYS * 86400})
    db.run("DELETE FROM sessions WHERE expires_at < ?", db.now())
    return token


def logout(token: str | None) -> None:
    if token:
        db.run("DELETE FROM sessions WHERE token = ?", token)


def current_user(ms_session: str | None = Cookie(default=None)) -> dict:
    """FastAPI 依賴：取得目前登入的使用者，沒登入就回 401。"""
    if not ms_session:
        raise HTTPException(401, "請先登入")
    row = db.one(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ? AND s.expires_at > ?",
        ms_session, db.now(),
    )
    if not row:
        raise HTTPException(401, "登入已過期，請重新登入")
    return row


def public_user(u: dict) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"]}
