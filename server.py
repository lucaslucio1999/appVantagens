#!/usr/bin/env python3
"""Aplicação web Vantagem: login, ofertas, histórico e comparação."""
from __future__ import annotations

import hmac
from html import escape
import json
import os
import re
import secrets
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template_string, request, send_from_directory, session, url_for
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from classificacao import classify_product

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("VANTAGEM_DB", ROOT / "data" / "vantagem.sqlite3"))
from database import init_db

_startup_db = init_db()
_startup_db.close()
app = Flask(__name__, static_folder=None)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = os.environ.get("VANTAGEM_SECRET", "")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "1") == "1", PERMANENT_SESSION_LIFETIME=60 * 60 * 12)


def format_datetime_br(value):
    if not value:
        return ""
    raw = str(value).strip()
    try:
        if len(raw) == 10:
            return datetime.fromisoformat(raw).strftime("%d/%m/%Y")
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone(timedelta(hours=-3))).strftime("%d/%m/%Y às %H:%M")
    except ValueError:
        return raw


def clean_analysis_summary(value):
    lines = []
    for line in str(value or "").replace("\r\n", "\n").split("\n"):
        is_bullet = line.lstrip().startswith("*")
        cleaned = re.sub(r"\*+", "", line).strip()
        if cleaned:
            lines.append(("• " if is_bullet else "") + cleaned)
    return "\n".join(lines)


app.jinja_env.filters["data_hora_br"] = format_datetime_br
app.jinja_env.filters["resumo_limpo"] = clean_analysis_summary

LOGIN = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Acesso · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body style='min-height:100vh;display:grid;place-items:center;padding:24px'><main style='width:min(420px,100%);background:#f9f8f3;border:1px solid #dcded5;padding:32px'><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><h1 style='font:600 32px "Playfair Display",Georgia,serif;margin:28px 0 8px'>Entrar</h1><p style='color:#73756d'>Acesse as ofertas da sua região.</p>{% if error %}<p role=alert style='color:#a33'>{{ error }}</p>{% endif %}<form method=post><input type=hidden name=csrf value='{{ csrf }}'><label style='display:block;margin:14px 0'>E-MAIL<input name=email type=email autocomplete=username required style='display:block;width:100%;padding:12px;margin-top:6px'></label><label style='display:block;margin:14px 0'>SENHA<input name=password type=password autocomplete=current-password required style='display:block;width:100%;padding:12px;margin-top:6px'></label><button class='button button-dark' style='width:100%;justify-content:center;margin-top:12px'>Acessar</button></form></main></body></html>"""
LOGIN = LOGIN.replace("</form></main>", "</form><p style='margin-top:18px'>Ainda não tem conta? <a href=/cadastro>Cadastre-se</a></p></main>")
REGISTRATION = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Criar conta · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body style='min-height:100vh;display:grid;place-items:center;padding:24px'><main style='width:min(440px,100%);background:#f9f8f3;border:1px solid #dcded5;padding:32px'><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><h1 style='font:600 32px "Playfair Display",Georgia,serif;margin:28px 0 8px'>Criar conta</h1><p style='color:#73756d'>Cadastre-se para acompanhar ofertas da sua região.</p>{% if error %}<p role=alert style='color:#a33'>{{error}}</p>{% endif %}<form method=post><input type=hidden name=csrf value='{{csrf}}'><label style='display:block;margin:14px 0'>E-MAIL<input name=email type=email autocomplete=email required maxlength=254 style='display:block;width:100%;padding:12px;margin-top:6px'></label><label style='display:block;margin:14px 0'>SENHA<input name=password type=password autocomplete=new-password minlength=12 required style='display:block;width:100%;padding:12px;margin-top:6px'><small>Use pelo menos 12 caracteres.</small></label><label style='display:block;margin:14px 0'>CIDADE<select name=city style='display:block;width:100%;padding:12px;margin-top:6px'><option>Viradouro</option><option>Bebedouro</option></select></label><button class='button button-dark' style='width:100%;justify-content:center;margin-top:12px'>Criar conta</button></form><p style='margin-top:18px'><a href=/login>Já tem conta? Entrar</a></p></main></body></html>"""
ACCOUNT = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Minha conta · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body><header class=topbar><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><form method=post action=/sair><input type=hidden name=csrf value='{{csrf}}'><button class=button>Encerrar sessão</button></form></header><main style='padding:48px 8%;max-width:760px;margin:auto'><div class=eyebrow>CONFIGURAÇÕES DA CONTA</div><h1 style='font:600 38px "Playfair Display",Georgia,serif'>Minha conta</h1>{% if msg %}<p role=status>{{msg}}</p>{% endif %}<p>Conta: <strong>{{email}}</strong></p><form method=post action=/conta><input type=hidden name=csrf value='{{csrf}}'><label style='display:block;margin:14px 0'>MINHA CIDADE<select name=city style='display:block;width:100%;padding:12px;margin-top:6px'><option {% if city=='Viradouro' %}selected{% endif %}>Viradouro</option><option {% if city=='Bebedouro' %}selected{% endif %}>Bebedouro</option></select></label><label style='display:flex;gap:8px;align-items:center;margin:18px 0'><input type=checkbox name=push_enabled value=1 {% if push_enabled %}checked{% endif %}> Receber avisos quando surgirem novas vantagens</label>{% if not is_admin %}<label style='display:block;margin:14px 0'>TROCAR SENHA (OPCIONAL)<input name=new_password type=password autocomplete=new-password minlength=12 placeholder='Deixe em branco para manter a senha' style='display:block;width:100%;padding:12px;margin-top:6px'></label>{% endif %}<button class='button button-dark' type=submit>Salvar configurações</button></form>{% if is_admin %}<p style='margin-top:24px'><a href=/admin/comparar>Comparações atuais →</a> · <a href=/admin/analises>Histórico de análises →</a> · <a href=/admin/configuracoes/gemini>Configurar Gemini →</a></p>{% endif %}<p style='margin-top:20px'><a href=/>← Voltar às ofertas</a></p></main></body></html>"""
COMPARISON = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Comparações · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body><header class=topbar><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><a href=/admin/analises>Análises feitas</a></header><main style='padding:48px 8%;max-width:1100px;margin:auto'><div class=eyebrow>COMPARAÇÃO DE PREÇOS</div><h1 style='font:600 38px "Playfair Display",Georgia,serif'>Ofertas equivalentes</h1><p>Comparação literal de nome e unidade entre os mercados. Preços de clube aparecem separados. O resumo Gemini interpreta estes valores, mas não altera preços nem confirma equivalência.</p>{% if analysis %}<article class=product-card style='margin:18px 0'><span class=product-category>ANÁLISE {{analysis.analysis_date}}</span><p>{{analysis.summary}}</p></article>{% endif %}{% if not pairs %}<p class=offers-empty>Sem produtos aprovados com o mesmo nome e cidade em mais de um mercado. O catálogo online do Savegnago é incluído quando a coleta consegue atualizá-lo.</p>{% endif %}{% for p in pairs %}<article class=product-card style='margin:12px 0'><h3>{{p.product}} · {{p.city}}</h3><p>{% for store,price in p.prices.items() %}{{store}}: {{'R$ %.2f'|format(price)}}{% if p.club_prices[store] %} · clube {{'R$ %.2f'|format(p.club_prices[store])}}{% endif %}{% if p.list_prices[store] and p.list_prices[store]>price %} · tabela {{'R$ %.2f'|format(p.list_prices[store])}}{% endif %}{% if not loop.last %} · {% endif %}{% endfor %}</p></article>{% endfor %}<form method=post action=/admin/analisar><input type=hidden name=csrf value='{{csrf}}'><button class='button button-dark'>Gerar resumo com Gemini e notificar este aparelho</button></form>{% if err %}<p>{{err}}</p>{% endif %}</main></body></html>"""
GEMINI_SETTINGS = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Configurar Gemini · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body><header class=topbar><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><form method=post action=/sair><input type=hidden name=csrf value='{{csrf}}'><button class=button>Encerrar sessão</button></form></header><main style='padding:48px 8%;max-width:760px;margin:auto'><div class=eyebrow>CONFIGURAÇÕES</div><h1 style='font:600 38px "Playfair Display",Georgia,serif'>Análise com Gemini</h1><p>A chave fica protegida no servidor e nunca é mostrada depois de salva. Ela será usada nos resumos de comparação.</p>{% if message %}<p role=status>{{message}}</p>{% endif %}<p>Status: <strong>{{'Chave configurada' if configured else 'Chave não configurada'}}</strong>{% if source %} · {{source}}{% endif %}</p><form method=post action=/admin/configuracoes/gemini><input type=hidden name=csrf value='{{csrf}}'><label style='display:block;margin:14px 0'>CHAVE DE API GEMINI<input name=api_key type=password autocomplete=new-password placeholder='Cole uma nova chave para substituir' style='display:block;width:100%;padding:12px;margin-top:6px'></label><label style='display:flex;gap:8px;align-items:center;margin:14px 0'><input type=checkbox name=clear_key value=1> Remover a chave salva</label><button class='button button-dark' type=submit>Salvar configuração</button></form><p style='margin-top:20px'><a href=/admin/comparar>← Voltar às comparações</a></p></main></body></html>"""
HISTORY = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Histórico de preços · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body><header class=topbar><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><a href=/conta>Minha conta</a></header><main style='padding:48px 8%;max-width:1000px;margin:auto'><div class=eyebrow>ACOMPANHAMENTO DE PREÇOS</div><h1 style='font:600 38px "Playfair Display",Georgia,serif'>Histórico de preços</h1><p>Preços observados nas coletas. As variações comparam cada registro ao anterior para o mesmo produto, mercado e cidade.</p><form method=get style='margin:20px 0'><label>CIDADE <select name=cidade><option {% if city=='Viradouro' %}selected{% endif %}>Viradouro</option><option {% if city=='Bebedouro' %}selected{% endif %}>Bebedouro</option></select></label> <button class='button button-dark'>Ver histórico</button></form>{% if not rows %}<p class=offers-empty>O histórico começa a ser preenchido nas próximas coletas horárias.</p>{% endif %}{% for r in rows %}<article class=product-card style='margin:10px 0'><div class=product-top><span class=product-category>{{r.store}} · {{r.city}}</span><span>{{r.observed_at|data_hora_br}}</span></div><h3>{{r.product}}</h3><p>Preço: <strong>R$ {{'%.2f'|format(r.price)}}</strong>{% if r.club_price %} · Clube R$ {{'%.2f'|format(r.club_price)}}{% endif %}{% if r.list_price %} · Tabela R$ {{'%.2f'|format(r.list_price)}}{% endif %} · {{r.unit or 'unidade'}}</p>{% if r.previous_price is not none %}<p>{% if r.price>r.previous_price %}Aumentou{% elif r.price<r.previous_price %}Diminuiu{% else %}Sem alteração{% endif %} em relação ao registro anterior: R$ {{'%.2f'|format(r.previous_price)}}{% if r.previous_price %} ({% if r.price>r.previous_price %}+{% endif %}{{'%.1f'|format((r.price-r.previous_price)/r.previous_price*100)}}%){% endif %}</p>{% endif %}</article>{% endfor %}<p><a href=/>← Voltar às ofertas</a></p></main></body></html>"""


ANALYSIS_HISTORY = """<!doctype html><html lang=pt-br><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Análises feitas · Vantagem</title><link rel=stylesheet href=/style.css?v=10><body><header class=topbar><a class=brand href=/><span class=brand-mark>v.</span><span>vantagem</span></a><a href=/conta>Minha conta</a></header><main style='padding:48px 8%;max-width:1000px;margin:auto'><div class=eyebrow>REGISTRO DO GEMINI</div><h1 style='font:600 38px "Playfair Display",Georgia,serif'>Análises feitas</h1><p>Resumo e preços usados em cada análise salva, da mais recente para a mais antiga.</p>{% if not rows %}<p class=offers-empty>Nenhuma análise salva ainda. As análises automáticas aparecem aqui quando as ofertas mudam.</p>{% endif %}{% for run in rows %}<article class=product-card style='margin:16px 0'><div class=product-top><span class=product-category>{{run.model}}</span><span>{{run.created_at|data_hora_br}}</span></div><p style='white-space:pre-line'>{{run.summary|resumo_limpo}}</p>{% if run.pairs %}<details style='margin-top:14px'><summary>Ver {{run.pairs|length}} comparações usadas</summary>{% for p in run.pairs %}<div style='border-top:1px solid #dcded5;margin-top:12px;padding-top:10px'><strong>{{p.product}} · {{p.city}}</strong><p>{% for store,price in p.prices.items() %}{{store}}: R$ {{'%.2f'|format(price)}}{% if p.club_prices.get(store) %} · clube R$ {{'%.2f'|format(p.club_prices[store])}}{% endif %}{% if not loop.last %} · {% endif %}{% endfor %}</p></div>{% endfor %}</details>{% endif %}</article>{% endfor %}<p style='margin-top:24px'><a href=/admin/comparar>← Voltar às comparações</a></p></main></body></html>"""

INTERNAL_NAV = """<nav class='primary-nav app-nav' aria-label='Navegação principal'><a href='/#ofertas'>Ofertas</a><a href='/historico'>Histórico</a><a href='/analises'>Análises</a><a href='/conta'>Minha conta</a></nav>"""


def render_internal_page(template: str, **context):
    template = template.replace("<a href=/conta>Minha conta</a>", "")
    template = template.replace("<a href=/admin/analises>Análises feitas</a>", "")
    template = template.replace("</header>", INTERNAL_NAV + "</header>", 1)
    template = template.replace("<main style='padding:48px 8%;max-width:760px;margin:auto'>", "<main class='app-page'>")
    template = template.replace("<main style='padding:48px 8%;max-width:1000px;margin:auto'>", "<main class='app-page'>")
    template = template.replace("<main style='padding:48px 8%;max-width:1100px;margin:auto'>", "<main class='app-page'>")
    return render_template_string(template, **context)


def gemini_env_file() -> Path:
    return Path(os.environ.get("VANTAGEM_ENV_FILE", "/etc/vantagem/vantagem.env"))


def gemini_key_file() -> Path:
    return DB_PATH.parent / "gemini_api_key"


def read_gemini_key() -> tuple[str, str]:
    key_path = gemini_key_file()
    try:
        saved = key_path.read_text(encoding="utf-8").strip()
        if saved:
            return saved, "configuração pela tela"
    except OSError:
        pass
    current = os.environ.get("GEMINI_API_KEY", "")
    env_path = gemini_env_file()
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("GEMINI_API_KEY="):
                val = line.partition("=")[2].strip().strip("\"'")
                if val:
                    return val, "configuração do servidor"
    except OSError:
        pass
    return current, "variável de ambiente" if current else ""


def save_gemini_key(value: str | None) -> None:
    path = gemini_key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not value:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    fd, temporary = tempfile.mkstemp(prefix=".gemini-key-", dir=str(path.parent), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.before_request
def protect_posts():
    sent = request.headers.get("X-CSRF-Token", "") if request.is_json else request.form.get("csrf", "")
    if request.method == "POST" and not hmac.compare_digest(str(sent), str(session.get("csrf", ""))):
        abort(400, "Token de segurança inválido")


def authenticated(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped


def admin_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("login", next=request.path))
        if session.get("role") != "admin":
            # Refresh older signed-in sessions after the account-role migration.
            with connect() as db:
                account = db.execute("SELECT id,role,city FROM users WHERE email=?", (session.get("user", ""),)).fetchone()
            if account:
                session.update(user_id=account["id"], role=account["role"], city=account["city"])
        if session.get("role") != "admin":
            abort(403)
        return fn(*args, **kwargs)
    return wrapped


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().casefold()
        expected_email = os.environ.get("VANTAGEM_USER", "").strip().casefold()
        password_hash = os.environ.get("VANTAGEM_PASSWORD_HASH", "")
        remote_addr = request.remote_addr or "unknown"
        with connect() as db:
            db.execute("DELETE FROM login_attempts WHERE attempted_at < datetime('now','-1 day')")
            failures = db.execute("SELECT count(*) FROM login_attempts WHERE remote_addr=? AND attempted_at >= datetime('now','-15 minutes')", (remote_addr,)).fetchone()[0]
        if failures >= 10:
            error = "Muitas tentativas. Aguarde 15 minutos e tente de novo."
            return render_template_string(LOGIN, error=error, csrf=csrf_token()), 429
        password = request.form.get("password", "")
        account = None
        is_admin_login = bool(expected_email and password_hash and hmac.compare_digest(email, expected_email) and check_password_hash(password_hash, password))
        if is_admin_login:
            with connect() as db:
                db.execute("INSERT INTO users(email,password_hash,role,city,push_enabled,created_at) VALUES(?,?, 'admin','Viradouro',1,?) ON CONFLICT(email) DO UPDATE SET password_hash=excluded.password_hash,role='admin'", (email, password_hash, datetime.now(timezone.utc).isoformat()))
                db.commit()
                account = db.execute("SELECT id,email,role,city FROM users WHERE email=?", (email,)).fetchone()
        else:
            with connect() as db:
                account = db.execute("SELECT id,email,password_hash,role,city FROM users WHERE email=?", (email,)).fetchone()
        if account and (is_admin_login or check_password_hash(account["password_hash"], password)):
            with connect() as db:
                db.execute("DELETE FROM login_attempts WHERE remote_addr=?", (remote_addr,))
                db.commit()
            session.clear()
            session["user"] = account["email"]
            session["user_id"] = account["id"]
            session["role"] = account["role"]
            session["city"] = account["city"]
            session["csrf"] = secrets.token_urlsafe(32)
            session.permanent = True
            next_path = request.args.get("next", "/")
            if not next_path.startswith("/") or next_path.startswith("//"):
                next_path = "/"
            return redirect(next_path)
        with connect() as db:
            db.execute("INSERT INTO login_attempts(remote_addr,attempted_at) VALUES(?,datetime('now'))", (remote_addr,))
            db.commit()
        error = "E-mail ou senha inválidos."
    return render_template_string(LOGIN, error=error, csrf=csrf_token())


@app.route("/cadastro", methods=["GET", "POST"])
def register():
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().casefold()
        password = request.form.get("password", "")
        city = request.form.get("city", "Viradouro")
        if len(email) > 254 or "@" not in email or any(ch.isspace() for ch in email):
            error = "Informe um e-mail válido."
        elif len(password) < 12 or len(password) > 128:
            error = "A senha precisa ter entre 12 e 128 caracteres."
        elif city not in {"Viradouro", "Bebedouro"}:
            error = "Selecione Viradouro ou Bebedouro."
        else:
            try:
                with connect() as db:
                    cur = db.execute("INSERT INTO users(email,password_hash,role,city,push_enabled,created_at) VALUES(?,?,'user',?,1,?)", (email, generate_password_hash(password), city, datetime.now(timezone.utc).isoformat()))
                    db.commit()
                    account_id = cur.lastrowid
                session.clear()
                session.update(user=email, user_id=account_id, role="user", city=city, csrf=secrets.token_urlsafe(32))
                session.permanent = True
                return redirect("/")
            except sqlite3.IntegrityError:
                error = "Já existe uma conta com esse e-mail. Entre ou use outro endereço."
    return render_template_string(REGISTRATION, error=error, csrf=csrf_token())


@app.get("/conta")
@authenticated
def account_page():
    with connect() as db:
        account = db.execute("SELECT email,city,push_enabled FROM users WHERE id=?", (session.get("user_id"),)).fetchone()
    if not account:
        abort(404)
    return render_internal_page(ACCOUNT, csrf=csrf_token(), email=account["email"], city=account["city"], push_enabled=bool(account["push_enabled"]), is_admin=session.get("role") == "admin", msg=request.args.get("msg"))


@app.post("/conta")
@authenticated
def save_account():
    city = request.form.get("city", "")
    password = request.form.get("new_password", "")
    if city not in {"Viradouro", "Bebedouro"}:
        abort(400, "Cidade inválida")
    is_admin = session.get("role") == "admin"
    if is_admin:
        password = ""
    if password and not 12 <= len(password) <= 128:
        return redirect(url_for("account_page", msg="A nova senha precisa ter entre 12 e 128 caracteres."))
    with connect() as db:
        if password:
            db.execute("UPDATE users SET city=?,push_enabled=?,password_hash=? WHERE id=?", (city, int(request.form.get("push_enabled") == "1"), generate_password_hash(password), session["user_id"]))
        else:
            db.execute("UPDATE users SET city=?,push_enabled=? WHERE id=?", (city, int(request.form.get("push_enabled") == "1"), session["user_id"]))
        db.commit()
    session["city"] = city
    return redirect(url_for("account_page", msg="Configurações salvas."))


@app.post("/sair")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/api/ofertas")
@authenticated
def offers():
    city = request.args.get("cidade") or session.get("city")
    if city not in {"Viradouro", "Bebedouro"}:
        abort(400, "Cidade inválida")
    with connect() as db:
        query = "SELECT id, product, normalized_product, price, list_price, club_price, unit, category, store, city, valid_from, valid_to, limited_by_cpf, source, confidence, status, collected_at FROM offers WHERE status='approved'"
        params: list[str] = []
        if city:
            query += " AND city=?"
            params.append(city)
        query += " ORDER BY store, product COLLATE NOCASE"
        rows = [dict(r) for r in db.execute(query, params)]
        favorite_products = {r["normalized_product"] for r in db.execute("SELECT normalized_product FROM favorite_products WHERE user_id=? AND city=?", (session["user_id"], city))}
        gemini_categories = {row["normalized_product"]: row["category"] for row in db.execute("SELECT normalized_product,category FROM product_categories")}
        for row in rows:
            normalized_product = row.pop("normalized_product")
            row["is_favorite"] = normalized_product in favorite_products
            row["category"] = gemini_categories.get(normalized_product) or classify_product(row["product"])
            history = db.execute("SELECT price,club_price FROM price_history WHERE store=? AND city=? AND normalized_product=(SELECT normalized_product FROM offers WHERE id=?) AND source=(SELECT source FROM offers WHERE id=?) ORDER BY observed_at DESC,id DESC LIMIT 2", (row["store"], row["city"], row["id"], row["id"])).fetchall()
            current_effective = row["club_price"] if row["store"] == "Iquegami" and row["club_price"] is not None else row["price"]
            previous_effective = (history[1]["club_price"] if row["store"] == "Iquegami" and history[1]["club_price"] is not None else history[1]["price"]) if len(history) > 1 else None
            row["previous_price"] = previous_effective
            if row["previous_price"] is None or not row["previous_price"] or current_effective == row["previous_price"]:
                row["price_change"] = "stable" if row["previous_price"] is not None else "new"
                row["price_change_percent"] = 0
            else:
                row["price_change"] = "up" if current_effective > row["previous_price"] else "down"
                row["price_change_percent"] = round((current_effective - row["previous_price"]) / row["previous_price"] * 100, 1)
        meta = {r["store"]: r["updated_at"] for r in db.execute("SELECT store, max(collected_at) AS updated_at FROM offers GROUP BY store")}
    return jsonify({"offers": rows, "updatedAt": meta})


@app.route("/api/favoritos", methods=["GET", "POST"])
@authenticated
def favorite_products_api():
    user_id = session.get("user_id")
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        product = " ".join(str(payload.get("product", "")).split())
        city = payload.get("city", session.get("city"))
        if city not in {"Viradouro", "Bebedouro"} or not product or len(product) > 160:
            abort(400, "Produto ou cidade inválidos")
        from database import normalize
        normalized = normalize(product)
        if not normalized:
            abort(400, "Informe o nome do produto")
        with connect() as db:
            db.execute("INSERT OR IGNORE INTO favorite_products(user_id,city,normalized_product,product,created_at) VALUES(?,?,?,?,?)", (user_id, city, normalized, product, datetime.now(timezone.utc).isoformat(timespec="seconds")))
            db.commit()
    city = request.args.get("cidade") or (payload.get("city") if request.method == "POST" else None) or session.get("city")
    if city not in {"Viradouro", "Bebedouro"}:
        abort(400, "Cidade inválida")
    with connect() as db:
        favorites = db.execute("SELECT id,product,normalized_product,city FROM favorite_products WHERE user_id=? AND city=? ORDER BY product COLLATE NOCASE", (user_id, city)).fetchall()
        result = []
        for favorite in favorites:
            prices = [dict(row) for row in db.execute("SELECT store,product,price,club_price,list_price,unit,valid_to FROM offers WHERE city=? AND normalized_product=? AND status='approved' AND (valid_to IS NULL OR valid_to>=date('now')) ORDER BY store", (city, favorite["normalized_product"]))]
            result.append({"id": favorite["id"], "product": favorite["product"], "city": favorite["city"], "prices": prices})
    return jsonify({"favorites": result, "csrf": csrf_token()})


@app.delete("/api/favoritos/<int:favorite_id>")
@authenticated
def remove_favorite(favorite_id: int):
    with connect() as db:
        db.execute("DELETE FROM favorite_products WHERE id=? AND user_id=?", (favorite_id, session.get("user_id")))
        db.commit()
    return jsonify({"ok": True})


@app.get("/historico")
@authenticated
def price_history_page():
    city = request.args.get("cidade") or session.get("city", "Viradouro")
    if city not in {"Viradouro", "Bebedouro"}:
        city = "Viradouro"
    with connect() as db:
        rows = [dict(row) for row in db.execute("""SELECT * FROM (
            SELECT h.*, LAG(price) OVER (PARTITION BY store,city,normalized_product,source ORDER BY observed_at,id) AS previous_price
            FROM price_history AS h WHERE city=?
        ) WHERE observed_at>=datetime('now','-90 days') ORDER BY observed_at DESC,id DESC LIMIT 500""", (city,))]
    return render_internal_page(HISTORY, rows=rows, city=city)


@app.get("/api/session")
@authenticated
def session_preferences():
    with connect() as db:
        account = db.execute("SELECT city,push_enabled FROM users WHERE id=?", (session.get("user_id"),)).fetchone()
    return jsonify({"userId": session.get("user_id"), "city": account["city"] if account else session.get("city", "Viradouro"), "pushEnabled": bool(account["push_enabled"]) if account else True, "role": session.get("role", "user")})


def matching_prices():
    with connect() as db:
        rows = db.execute("SELECT normalized_product,product,city,store,price,club_price,list_price,unit FROM offers WHERE status='approved' AND (valid_to IS NULL OR valid_to>=date('now')) ORDER BY city,normalized_product,store").fetchall()
    groups = {}
    for row in rows:
        key = (row["city"], row["normalized_product"])
        groups.setdefault(key, {"product": row["product"], "city": row["city"], "unit": row["unit"], "prices": {}, "club_prices": {}, "list_prices": {}})
        groups[key]["prices"][row["store"]] = row["price"]
        groups[key]["club_prices"][row["store"]] = row["club_price"]
        groups[key]["list_prices"][row["store"]] = row["list_price"]
    return [item for item in groups.values() if len(item["prices"]) > 1 and item["unit"] == ""]


@app.get("/admin/comparar")
@admin_required
def comparison_page():
    with connect() as db:
        analysis = db.execute("SELECT * FROM daily_analysis ORDER BY analysis_date DESC LIMIT 1").fetchone()
    return render_internal_page(COMPARISON, pairs=matching_prices(), analysis=analysis, csrf=csrf_token(), err=request.args.get("erro"))


@app.get("/analises")
@app.get("/admin/analises")
@authenticated
def analysis_history_page():
    with connect() as db:
        saved = db.execute("SELECT created_at,model,input_json,summary FROM analysis_runs ORDER BY created_at DESC,id DESC LIMIT 100").fetchall()
        legacy = db.execute("SELECT analysis_date,created_at,model,input_json,summary FROM daily_analysis ORDER BY analysis_date DESC LIMIT 100").fetchall()
    rows = []
    summaries = set()
    for item in saved:
        try:
            pairs = json.loads(item["input_json"])
            if not isinstance(pairs, list):
                pairs = []
        except (TypeError, json.JSONDecodeError):
            pairs = []
        rows.append({"created_at": item["created_at"], "model": item["model"], "summary": item["summary"], "pairs": pairs})
        summaries.add(item["summary"])
    for item in legacy:
        if item["summary"] in summaries:
            continue
        try:
            pairs = json.loads(item["input_json"])
            if not isinstance(pairs, list):
                pairs = []
        except (TypeError, json.JSONDecodeError):
            pairs = []
        rows.append({"created_at": item["created_at"] or item["analysis_date"], "model": item["model"], "summary": item["summary"], "pairs": pairs})
        summaries.add(item["summary"])
    rows.sort(key=lambda row: row["created_at"] or "", reverse=True)
    return render_internal_page(ANALYSIS_HISTORY, rows=rows[:100])


@app.get("/admin/configuracoes/gemini")
@admin_required
def gemini_settings():
    key, source = read_gemini_key()
    return render_internal_page(GEMINI_SETTINGS, csrf=csrf_token(), message=request.args.get("msg"), configured=bool(key), source=source)


@app.post("/admin/configuracoes/gemini")
@admin_required
def save_gemini_settings():
    if request.form.get("clear_key") == "1":
        save_gemini_key(None)
        return redirect(url_for("gemini_settings", msg="Chave removida. A alteração já está ativa."))
    key = request.form.get("api_key", "").strip()
    if key:
        if len(key) > 500 or any(ch.isspace() for ch in key):
            abort(400, "Formato de chave inválido")
        try:
            save_gemini_key(key)
        except OSError:
            return redirect(url_for("gemini_settings", msg="Não foi possível salvar. Verifique a permissão de escrita do servidor."))
        return redirect(url_for("gemini_settings", msg="Chave salva e pronta para uso."))
    return redirect(url_for("gemini_settings", msg="Informe uma chave nova ou marque a opção para removê-la."))


@app.post("/admin/analisar")
@admin_required
def analyze_and_notify():
    from analise import analyze_and_save
    try:
        summary = analyze_and_save(matching_prices())
    except Exception as exc:
        app.logger.exception("Falha ao gerar análise Gemini")
        return redirect(url_for("comparison_page", erro=f"Análise indisponível: {type(exc).__name__}"))
    try:
        delivered = send_push(summary, user_id=session.get("user_id"))
        msg = "Resumo atualizado e aviso enviado." if delivered else "Resumo atualizado; este aparelho ainda não está inscrito nos avisos."
        return redirect(url_for("comparison_page", erro=msg))
    except Exception as exc:
        app.logger.exception("Resumo gerado, mas o aviso push falhou")
        return redirect(url_for("comparison_page", erro=f"Resumo gerado; aviso não enviado ({type(exc).__name__})."))


@app.get("/api/push/public-key")
@authenticated
def push_public_key():
    return jsonify({"publicKey": os.environ.get("VAPID_PUBLIC_KEY", ""), "csrf": csrf_token()})


@app.post("/api/push/subscribe")
@authenticated
def push_subscribe():
    payload = request.get_json(silent=True) or {}
    endpoint = payload.get("endpoint")
    if not endpoint or not isinstance(payload, dict):
        abort(400)
    with connect() as db:
        db.execute("INSERT INTO push_subscriptions(endpoint,subscription_json,user_id,created_at) VALUES(?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET subscription_json=excluded.subscription_json,user_id=excluded.user_id", (endpoint, __import__("json").dumps(payload), session.get("user_id"), datetime.now(timezone.utc).isoformat()))
        db.commit()
    return jsonify({"ok": True})


@app.delete("/api/push/subscribe")
@authenticated
def push_unsubscribe():
    payload = request.get_json(silent=True) or {}
    with connect() as db:
        if session.get("user_id") is None:
            db.execute("DELETE FROM push_subscriptions WHERE endpoint=? AND user_id IS NULL", (payload.get("endpoint", ""),))
        else:
            db.execute("DELETE FROM push_subscriptions WHERE endpoint=? AND user_id=?", (payload.get("endpoint", ""), session["user_id"]))
        db.commit()
    return jsonify({"ok": True})


def send_push(message: str, user_id: int | None = None, user_ids: list[int] | None = None) -> int:
    from pywebpush import WebPushException, webpush
    private_key = os.environ.get("VAPID_PRIVATE_KEY", "")
    subject = os.environ.get("VAPID_SUBJECT", "mailto:admin@example.com")
    with connect() as db:
        if user_ids is not None:
            if not user_ids:
                return 0
            marks = ",".join("?" for _ in user_ids)
            subscriptions = [dict(row) for row in db.execute(f"SELECT * FROM push_subscriptions WHERE user_id IN ({marks})", user_ids)]
        elif user_id is None:
            subscriptions = [dict(row) for row in db.execute("SELECT * FROM push_subscriptions WHERE user_id IS NULL")]
        else:
            subscriptions = [dict(row) for row in db.execute("SELECT * FROM push_subscriptions WHERE user_id=?", (user_id,))]
    if not subscriptions:
        return 0
    if not private_key:
        raise RuntimeError("Chaves VAPID não configuradas")
    delivered = 0
    for sub in subscriptions:
        try:
            webpush(subscription_info=__import__("json").loads(sub["subscription_json"]), data=__import__("json").dumps({"title": "Vantagem: novas ofertas", "body": message[:240]}), vapid_private_key=private_key, vapid_claims={"sub": subject})
            delivered += 1
        except WebPushException as exc:
            if getattr(exc.response, "status_code", None) in (404, 410):
                with connect() as db:
                    db.execute("DELETE FROM push_subscriptions WHERE id=?", (sub["id"],))
                    db.commit()
    return delivered



@app.get("/")
@authenticated
def index():
    return send_from_directory(ROOT, "index.html")


@app.get("/<path:path>")
def static_files(path):
    public_assets = {"style.css", "app.js", "icon.svg", "manifest.webmanifest", "sw.js"}
    if path not in public_assets:
        if not session.get("user"):
            return redirect(url_for("login", next=request.path))
    if path.startswith(("data/", "deploy/")) or path.endswith((".py", ".sqlite3", ".db", ".env")):
        abort(404)
    return send_from_directory(ROOT, path)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8000")), debug=False)
