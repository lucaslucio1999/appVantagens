#!/usr/bin/env python3
"""Coleta preços estruturados do catálogo semanal público Savegnago Bebedouro."""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone

import requests

from database import init_db, normalize

BASE = "https://www.savegnago.com.br/bebedouro"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; VantagemOffers/1.0; +https://www.savegnago.com.br/)"}
PRODUCT_KEY = re.compile(r"^Product:.*")


def parse_page(html: str) -> list[dict]:
    marker = "__STATE__ = "
    pos = html.find(marker)
    if pos < 0:
        raise ValueError("A página não contém o catálogo estruturado VTEX.")
    state, _ = json.JSONDecoder().raw_decode(html[pos + len(marker):])
    products = []
    for key, product in state.items():
        if not PRODUCT_KEY.match(key) or not isinstance(product, dict) or not product.get("productId") or not product.get("productName"):
            continue
        offer_key = f'${key}.items({{"filter":"ALL_AVAILABLE"}}).0.sellers.0.commertialOffer'
        offer = state.get(offer_key)
        if not isinstance(offer, dict):
            continue
        price, list_price = offer.get("Price"), offer.get("ListPrice")
        if not isinstance(price, (int, float)) or price <= 0 or not isinstance(list_price, (int, float)) or list_price <= 0:
            continue
        name = re.sub(r"\s+", " ", product["productName"]).strip()
        if not name or len(name) > 180:
            continue
        categories = product.get("categories") or {}
        category_paths = categories.get("json", []) if isinstance(categories, dict) else categories
        path_parts = str(category_paths[0] if category_paths else "").strip("/").split("/")
        category = path_parts[-1].replace("-", " ").title() if path_parts and path_parts[-1] else "Mercearia"
        products.append({"product": name, "price": float(price), "list_price": float(list_price), "category": category, "product_id": str(product["productId"])})
    return products


def collect() -> tuple[list[dict], int]:
    session = requests.Session()
    session.headers.update(HEADERS)
    all_products: dict[str, dict] = {}
    page_count = 0
    previous_signature = None
    for page in range(1, 21):
        url = BASE if page == 1 else f"{BASE}?page={page}"
        response = session.get(url, timeout=60)
        response.raise_for_status()
        products = parse_page(response.text)
        if not products:
            break
        signature = tuple(sorted(p["product_id"] for p in products))
        if signature == previous_signature:
            break
        previous_signature = signature
        page_count += 1
        all_products.update({p["product_id"]: p for p in products})
        time.sleep(0.4)
    if not all_products:
        raise RuntimeError("Nenhum produto com preço válido no catálogo público.")
    return list(all_products.values()), page_count


def save(products: list[dict]) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with init_db() as db:
        # Mark the previous catalog snapshot as historical, then upsert the new
        # catalog atomically. On a failed fetch this function is never called.
        db.execute("UPDATE offers SET status='expired' WHERE store='Savegnago' AND city='Bebedouro' AND source=? AND status='approved'", (BASE,))
        for product in products:
            db.execute("""INSERT INTO offers(store,city,product,normalized_product,price,list_price,club_price,unit,category,source,confidence,status,collected_at)
            VALUES(?,?,?,?,?,?,NULL,'',?,?,1.0,'approved',?)
            ON CONFLICT(store,city,normalized_product,price,source) DO UPDATE SET list_price=excluded.list_price,category=excluded.category,collected_at=excluded.collected_at,status='approved'""", ("Savegnago", "Bebedouro", product["product"], normalize(product["product"]), product["price"], product["list_price"], product["category"], BASE, now))
        db.commit()


def main() -> int:
    products, pages = collect()
    save(products)
    print(json.dumps({"store": "Savegnago", "city": "Bebedouro", "pages": pages, "offers": len(products)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"Savegnago: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
