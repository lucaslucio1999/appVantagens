#!/usr/bin/env python3
"""Schema e migração inicial do SQLite para o Vantagem."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("VANTAGEM_DB", ROOT / "data" / "vantagem.sqlite3"))
JSON_SOURCE = ROOT / "data" / "ofertas.json"

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS offers (
  id INTEGER PRIMARY KEY,
  store TEXT NOT NULL,
  city TEXT NOT NULL,
  product TEXT NOT NULL,
  normalized_product TEXT NOT NULL,
  price REAL NOT NULL CHECK(price > 0),
  list_price REAL CHECK(list_price IS NULL OR list_price > 0),
  club_price REAL CHECK(club_price IS NULL OR club_price > 0),
  unit TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT 'Mercearia',
  valid_from TEXT,
  valid_to TEXT,
  limited_by_cpf INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1 CHECK(confidence >= 0 AND confidence <= 1),
  status TEXT NOT NULL DEFAULT 'approved' CHECK(status IN ('approved','review','rejected','expired')),
  review_reason TEXT,
  extracted_text TEXT,
  collected_at TEXT NOT NULL,
  reviewed_at TEXT,
  UNIQUE(store, city, normalized_product, price, source)
);
CREATE INDEX IF NOT EXISTS idx_offers_city_store ON offers(city, store, status);
CREATE INDEX IF NOT EXISTS idx_offers_product ON offers(normalized_product);
CREATE TABLE IF NOT EXISTS price_history (
  id INTEGER PRIMARY KEY,
  store TEXT NOT NULL,
  city TEXT NOT NULL,
  normalized_product TEXT NOT NULL,
  product TEXT NOT NULL,
  price REAL NOT NULL CHECK(price > 0),
  club_price REAL CHECK(club_price IS NULL OR club_price > 0),
  list_price REAL CHECK(list_price IS NULL OR list_price > 0),
  unit TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  observed_at TEXT NOT NULL,
  offer_id INTEGER REFERENCES offers(id) ON DELETE SET NULL,
  UNIQUE(store,city,normalized_product,source,observed_at)
);
CREATE INDEX IF NOT EXISTS idx_price_history_product_time ON price_history(city,store,normalized_product,observed_at DESC);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY,
  offer_id INTEGER REFERENCES offers(id),
  channel TEXT NOT NULL,
  recipient TEXT NOT NULL,
  message TEXT NOT NULL,
  sent_at TEXT,
  status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS push_subscriptions (
  id INTEGER PRIMARY KEY,
  endpoint TEXT NOT NULL UNIQUE,
  subscription_json TEXT NOT NULL,
  user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
  city TEXT NOT NULL DEFAULT 'Viradouro' CHECK(city IN ('Viradouro','Bebedouro')),
  push_enabled INTEGER NOT NULL DEFAULT 1 CHECK(push_enabled IN (0,1)),
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS analysis_runs (
  id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  model TEXT NOT NULL,
  snapshot_hash TEXT NOT NULL UNIQUE,
  input_json TEXT NOT NULL,
  summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS product_categories (
  normalized_product TEXT PRIMARY KEY,
  product TEXT NOT NULL,
  category TEXT NOT NULL,
  source TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS favorite_products (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  city TEXT NOT NULL CHECK(city IN ('Viradouro','Bebedouro')),
  normalized_product TEXT NOT NULL,
  product TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(user_id,city,normalized_product)
);
CREATE INDEX IF NOT EXISTS idx_favorite_products_lookup ON favorite_products(city,normalized_product);
CREATE TABLE IF NOT EXISTS daily_analysis (
  id INTEGER PRIMARY KEY,
  analysis_date TEXT NOT NULL UNIQUE,
  model TEXT NOT NULL,
  input_json TEXT NOT NULL,
  summary TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (
  id INTEGER PRIMARY KEY,
  remote_addr TEXT NOT NULL,
  attempted_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_attempts_ip_time ON login_attempts(remote_addr, attempted_at);
"""


def normalize(text: str) -> str:
    import re
    import unicodedata
    folded = unicodedata.normalize("NFKD", text.casefold())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", folded))


def record_current_price_snapshot(db: sqlite3.Connection) -> list[dict]:
    """Record this collection and return products whose advertised price changed."""
    observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    changes = []
    offers = db.execute("SELECT * FROM offers WHERE status='approved' AND (valid_to IS NULL OR valid_to>=date('now')) ORDER BY store,city,normalized_product,id").fetchall()
    for offer in offers:
        previous = db.execute(
            "SELECT price,club_price,list_price,observed_at FROM price_history WHERE store=? AND city=? AND normalized_product=? ORDER BY observed_at DESC,id DESC LIMIT 1",
            (offer["store"], offer["city"], offer["normalized_product"], offer["source"]),
        ).fetchone()
        changed = bool(previous and any(previous[key] != offer[key] for key in ("price", "club_price", "list_price")))
        if changed:
            changes.append({"store": offer["store"], "city": offer["city"], "product": offer["product"], "normalized_product": offer["normalized_product"], "old_price": previous["price"], "price": offer["price"], "old_club_price": previous["club_price"], "club_price": offer["club_price"], "old_list_price": previous["list_price"], "list_price": offer["list_price"]})
        elif previous is None:
            changes.append({"store": offer["store"], "city": offer["city"], "product": offer["product"], "normalized_product": offer["normalized_product"], "old_price": None, "price": offer["price"], "old_club_price": None, "club_price": offer["club_price"], "old_list_price": None, "list_price": offer["list_price"], "new_offer": True})
        elif previous and previous["observed_at"][:10] == observed_at[:10]:
            continue
        db.execute("""INSERT OR IGNORE INTO price_history
            (store,city,normalized_product,product,price,club_price,list_price,unit,source,observed_at,offer_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (offer["store"], offer["city"], offer["normalized_product"], offer["product"], offer["price"], offer["club_price"], offer["list_price"], offer["unit"], offer["source"], observed_at, offer["id"]))
    return changes


def init_db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    columns = {row[1] for row in db.execute("PRAGMA table_info(offers)")}
    if "list_price" not in columns:
        db.execute("ALTER TABLE offers ADD COLUMN list_price REAL")
        db.commit()
    push_columns = {row[1] for row in db.execute("PRAGMA table_info(push_subscriptions)")}
    if "user_id" not in push_columns:
        db.execute("ALTER TABLE push_subscriptions ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE")
    db.execute("CREATE INDEX IF NOT EXISTS idx_push_subscriptions_user ON push_subscriptions(user_id)")
    seeded = db.execute("SELECT 1 FROM app_state WHERE key='price_history_seeded' LIMIT 1").fetchone()
    if not seeded:
        db.execute("""INSERT OR IGNORE INTO price_history
            (store,city,normalized_product,product,price,club_price,list_price,unit,source,observed_at,offer_id)
            SELECT store,city,normalized_product,product,price,club_price,list_price,unit,source,collected_at,id
            FROM offers WHERE status IN ('approved','expired')""")
        db.execute("INSERT INTO app_state(key,value,updated_at) VALUES('price_history_seeded','1',datetime('now'))")
    pdf_disabled = db.execute("SELECT 1 FROM app_state WHERE key='savegnago_pdf_disabled' LIMIT 1").fetchone()
    if not pdf_disabled:
        catalog_source = "https://www.savegnago.com.br/bebedouro"
        db.execute("UPDATE offers SET status='expired' WHERE store='Savegnago' AND city='Bebedouro' AND source<>? AND status='approved'", (catalog_source,))
        db.execute("UPDATE offers SET status='rejected' WHERE store='Savegnago' AND city='Bebedouro' AND source<>? AND status='review'", (catalog_source,))
        db.execute("INSERT INTO app_state(key,value,updated_at) VALUES('savegnago_pdf_disabled','1',datetime('now'))")
    db.commit()
    return db


def migrate_json(db: sqlite3.Connection) -> int:
    if not JSON_SOURCE.exists():
        return 0
    doc = json.loads(JSON_SOURCE.read_text(encoding="utf-8"))
    added = 0
    for city, entry in doc.get("cities", {}).items():
        for offer in entry.get("offers", []):
            product = str(offer.get("product", "")).strip()
            try:
                price = float(offer["price"])
            except (KeyError, ValueError, TypeError):
                continue
            if not product or price <= 0:
                continue
            cur = db.execute(
                """INSERT OR IGNORE INTO offers
                (store,city,product,normalized_product,price,club_price,unit,category,valid_from,valid_to,limited_by_cpf,source,confidence,status,collected_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (offer.get("store", "Iquegami"), city, product, normalize(product), price, offer.get("clubPrice"), offer.get("unit", ""), offer.get("category", "Mercearia"), None, offer.get("validTo"), int(bool(offer.get("limitedByCpf"))), offer.get("source", entry.get("source", "")), 1.0, "approved", offer.get("collectedAt", entry.get("updatedAt", datetime.now(timezone.utc).isoformat()))),
            )
            added += cur.rowcount
            source = offer.get("source", entry.get("source", ""))
            row = db.execute("SELECT id,collected_at FROM offers WHERE store=? AND city=? AND normalized_product=? AND price=? AND source=? ORDER BY id DESC LIMIT 1", (offer.get("store", "Iquegami"), city, normalize(product), price, source)).fetchone()
            if row:
                db.execute("""INSERT OR IGNORE INTO price_history(store,city,normalized_product,product,price,club_price,list_price,unit,source,observed_at,offer_id)
                    SELECT store,city,normalized_product,product,price,club_price,list_price,unit,source,collected_at,id FROM offers WHERE id=?""", (row["id"],))
    db.commit()
    return added


if __name__ == "__main__":
    with init_db() as connection:
        count = migrate_json(connection)
        total = connection.execute("SELECT count(*) FROM offers").fetchone()[0]
        history = connection.execute("SELECT count(*) FROM price_history").fetchone()[0]
    print(f"Banco pronto: {DB}; {count} ofertas migradas; {total} no total; {history} registros no histórico.")
