"""Sign-in: Google OAuth, email and password (with self sign-up that an admin activates), a dev-only login,
and request dependencies."""
from datetime import datetime, timezone
from urllib.parse import quote_plus

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import AuditLog, User
from .security import (hash_password, login_failed, login_locked, login_succeeded, verify_csrf,
                       verify_password)
from .seed.seed import provision_customer
from .web import templates

router = APIRouter()
oauth = OAuth()
_s = get_settings()
if _s.google_client_id:
    oauth.register(name="google", client_id=_s.google_client_id, client_secret=_s.google_client_secret,
                   server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
                   client_kwargs={"scope": "openid email profile"})


_PASSWORD_CHANGE_PATHS = ("/account", "/admin/account", "/legal", "/logout")
MIN_PASSWORD = 12
SIGNUP_KEY = "signup"            # Setting row: {"enabled": bool}; self sign-up is on unless an admin turns it off


def signup_enabled(db: Session) -> bool:
    from .seed.seed import setting
    return bool((setting(db, SIGNUP_KEY) or {}).get("enabled", True))


def password_problem(new: str, confirm: str) -> str:
    """Why a new password is not acceptable, or "" if it is."""
    if new != confirm:
        return "The passwords don't match."
    if len(new) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(new) > 256:
        return "Use at most 256 characters."
    return ""


class LoginRequired(Exception):
    pass


class AdminRequired(Exception):
    pass


class PasswordChangeRequired(Exception):
    pass


class PoliciesRequired(Exception):
    pass


def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(User, uid)
    if not user or not user.is_active:
        request.session.clear()
        return None
    return user


def require_user(request: Request, user: User | None = Depends(current_user), db: Session = Depends(get_db)) -> User:
    if not user:
        raise LoginRequired()
    # Anyone signed in with a temporary password sets their own before doing anything else.
    if (user.must_change_password and request.session.get("pw_login")
            and not request.url.path.startswith(_PASSWORD_CHANGE_PATHS)):
        raise PasswordChangeRequired()
    # Everyone accepts the privacy notice, acceptable use policy and terms (current version) before using the range.
    from .legal import needs_acceptance
    if not request.url.path.startswith(("/legal", "/admin/account", "/admin/policies", "/account")) and needs_acceptance(db, user):
        raise PoliciesRequired()
    return user


def require_admin(request: Request, user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise AdminRequired()
    # An admin signed in with a temporary password must set their own before using the panel.
    if user.must_change_password and request.session.get("pw_login") and not request.url.path.startswith("/admin/account"):
        raise PasswordChangeRequired()
    return user


def _login(request: Request, db: Session, email: str, name: str = "", picture: str = "", role: str | None = None) -> User:
    s = get_settings()
    email = email.lower().strip()
    user = db.query(User).filter_by(email=email).first()
    if not user:
        user = User(email=email, name=name or email.split("@")[0], picture=picture,
                    role="admin" if email in s.admin_email_list else "customer")
        db.add(user)
        db.commit()
    if role and s.dev_login_enabled:
        user.role = role
    if email in s.admin_email_list and user.role != "admin":
        user.role = "admin"
    user.name = name or user.name
    user.picture = picture or user.picture
    user.last_login = datetime.now(timezone.utc)
    db.commit()
    provision_customer(db, user)
    db.add(AuditLog(user_id=user.id, event="login", summary=f"{email} signed in"))
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    return user


@router.get("/login")
def login_page(request: Request, error: str = "", db: Session = Depends(get_db)):
    s = get_settings()
    return templates.TemplateResponse(request, "login.html", {
        "google_enabled": bool(s.google_client_id), "dev_login": s.dev_login_enabled, "error": error,
        "notice": request.session.pop("login_notice", None), "signup_enabled": signup_enabled(db)})


_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


@router.post("/auth/password")
def password_login(request: Request, email: str = Form(...), password: str = Form(...), csrf: str = Form(""),
                   db: Session = Depends(get_db)):
    """Email and password sign-in: admins created at install time (works before Google is configured), learners
    an admin added with a temporary password, and learners who signed up and have been activated."""
    verify_csrf(request, csrf)
    email = email.lower().strip()
    key = f"{request.client.host if request.client else '?'}|{email}"
    if login_locked(key):
        return RedirectResponse("/login?error=Too+many+attempts.+Try+again+in+15+minutes.", status_code=303)
    user = db.query(User).filter_by(email=email).first()
    ok = verify_password(password, user.password_hash if user and user.password_hash else _DUMMY_HASH)
    if ok and user and user.password_hash and user.pending_approval:
        # Only said after the right password, so it doesn't reveal which addresses have signed up.
        login_succeeded(key)
        return RedirectResponse("/login?error=Your+account+is+waiting+for+an+administrator+to+activate+it.", status_code=303)
    if not (ok and user and user.password_hash and user.is_active):
        login_failed(key)
        db.add(AuditLog(user_id=user.id if user else None, event="login_failed", summary=f"password sign-in failed for {email}"))
        db.commit()
        return RedirectResponse("/login?error=Wrong+email+or+password", status_code=303)
    login_succeeded(key)
    user.last_login = datetime.now(timezone.utc)
    db.commit()
    provision_customer(db, user)
    db.add(AuditLog(user_id=user.id, event="login", summary=f"{email} signed in with password"))
    db.commit()
    request.session.clear()
    request.session["uid"] = user.id
    request.session["pw_login"] = True
    if user.must_change_password:
        return RedirectResponse("/admin/account" if user.is_admin else "/account", status_code=303)
    return RedirectResponse("/admin" if user.is_admin else "/", status_code=303)


@router.get("/signup")
def signup_page(request: Request, error: str = "", db: Session = Depends(get_db)):
    if not signup_enabled(db):
        return RedirectResponse("/login?error=Sign-up+is+closed.+Ask+your+trainer+for+an+account.", status_code=303)
    return templates.TemplateResponse(request, "signup.html", {"error": error, "min_password": MIN_PASSWORD})


@router.post("/signup")
def signup(request: Request, name: str = Form(""), email: str = Form(...), password: str = Form(...),
           confirm: str = Form(...), csrf: str = Form(""), db: Session = Depends(get_db)):
    """Self sign-up without Google. The account starts inactive; an admin activates it under Admin → Users."""
    verify_csrf(request, csrf)
    s = get_settings()
    if not signup_enabled(db):
        return RedirectResponse("/login?error=Sign-up+is+closed.+Ask+your+trainer+for+an+account.", status_code=303)
    ip_key = f"signup|{request.client.host if request.client else '?'}"
    if login_locked(ip_key, limit=10, window=3600):
        return RedirectResponse("/signup?error=Too+many+sign-ups+from+this+network.+Try+again+later.", status_code=303)
    email, name = email.lower().strip(), " ".join(name.split())[:200]
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 320 or any(c.isspace() for c in email):
        return RedirectResponse("/signup?error=Enter+a+valid+email+address.", status_code=303)
    if s.allowed_domain_list and email.split("@")[-1] not in s.allowed_domain_list:
        return RedirectResponse("/signup?error=This+email+domain+is+not+allowed.", status_code=303)
    problem = password_problem(password, confirm)
    if problem:
        return RedirectResponse("/signup?error=" + quote_plus(problem), status_code=303)
    login_failed(ip_key)                 # counts sign-ups per IP, not failures
    if not db.query(User).filter_by(email=email).first():
        u = User(email=email, name=name or email.split("@")[0], role="customer", is_active=False,
                 pending_approval=True, password_hash=hash_password(password))
        db.add(u)
        db.commit()
        db.add(AuditLog(user_id=u.id, event="signup", summary=f"{email} signed up; waiting for activation"))
        db.commit()
    # Same answer whether or not the address already had an account, so sign-up can't be used to probe for users.
    request.session["login_notice"] = ("Thanks. An administrator will activate your account; then sign in here "
                                       "with your email and password.")
    return RedirectResponse("/login", status_code=303)


@router.get("/account")
def my_account(request: Request, user: User = Depends(require_user)):
    if user.is_admin:
        return RedirectResponse("/admin/account", status_code=303)
    return templates.TemplateResponse(request, "account.html", {
        "user": user, "min_password": MIN_PASSWORD, "flash": request.session.pop("flash", None)})


@router.post("/account/password")
def my_account_password(request: Request, current: str = Form(""), new: str = Form(...), confirm: str = Form(...),
                        csrf: str = Form(""), db: Session = Depends(get_db), user: User = Depends(require_user)):
    verify_csrf(request, csrf)
    problem = password_problem(new, confirm)
    if user.password_hash and not verify_password(current, user.password_hash):
        problem = "Current password is wrong."
    if problem:
        request.session["flash"] = {"msg": problem, "kind": "error"}
        return RedirectResponse("/account", status_code=303)
    was_temporary = user.must_change_password
    user.password_hash, user.must_change_password = hash_password(new), False
    db.add(AuditLog(user_id=user.id, event="account", summary=f"{user.email} changed their password"))
    db.commit()
    if was_temporary:
        return RedirectResponse("/", status_code=303)
    request.session["flash"] = {"msg": "Password updated.", "kind": "ok"}
    return RedirectResponse("/account", status_code=303)


@router.get("/auth/google")
async def auth_google(request: Request):
    s = get_settings()
    if not s.google_client_id:
        return RedirectResponse("/login?error=Google+sign-in+is+not+configured", status_code=303)
    return await oauth.google.authorize_redirect(request, s.base_url.rstrip("/") + "/auth/callback")


@router.get("/auth/callback")
async def auth_callback(request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError as e:
        return RedirectResponse(f"/login?error=Sign-in+failed:+{e.error}", status_code=303)
    info = token.get("userinfo") or {}
    email = (info.get("email") or "").lower()
    if not email or not info.get("email_verified", False):
        return RedirectResponse("/login?error=Your+Google+email+is+not+verified", status_code=303)
    if s.allowed_domain_list and email.split("@")[-1] not in s.allowed_domain_list and email not in s.admin_email_list:
        return RedirectResponse("/login?error=This+email+domain+is+not+allowed", status_code=303)
    existing = db.query(User).filter_by(email=email).first()
    if existing and existing.pending_approval:
        return RedirectResponse("/login?error=Your+account+is+waiting+for+an+administrator+to+activate+it.", status_code=303)
    if existing and not existing.is_active:
        return RedirectResponse("/login?error=Your+account+is+disabled", status_code=303)
    _login(request, db, email, info.get("name", ""), info.get("picture", ""))
    return RedirectResponse("/", status_code=303)


@router.post("/auth/dev")
def dev_login(request: Request, email: str = Form(...), role: str = Form("customer"), csrf: str = Form(""),
              db: Session = Depends(get_db)):
    if not get_settings().dev_login_enabled:
        return RedirectResponse("/login?error=Dev+login+is+disabled", status_code=303)
    verify_csrf(request, csrf)
    if role not in ("customer", "staff", "hr", "admin"):
        role = "customer"
    _login(request, db, email, email.split("@")[0].replace(".", " ").title(), role=role)
    return RedirectResponse("/", status_code=303)


@router.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    verify_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
