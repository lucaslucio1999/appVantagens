#!/usr/bin/env python3
"""Coleta ofertas visíveis nos encartes públicos do Iquegami.

Uso: python coletar_ofertas.py [--output data/ofertas.json]
Instalação inicial: pip install -r requirements.txt && playwright install chromium
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

BASE = "https://iquegami.online/encarte/vitrine.php?loja={}"
CITIES = ("Viradouro", "Bebedouro")
PRICE_RE = re.compile(r"R\$\s*([\d.]+,\d{2})", re.I)


def number_br(value: str) -> float:
    return float(value.replace(".", "").replace(",", "."))


def category_from_product(product: str) -> str:
    value = unicodedata.normalize("NFKD", product.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    words = set(re.findall(r"[a-z0-9]+", value))
    groups = {
        "Carnes e frios": ("carne", "frango", "linguica", "bacon", "presunto", "mortadela", "salsicha", "peixe", "tilapia", "costela", "pernil", "sassami", "mussarela", "suino", "bovino", "bisteca", "panceta", "cupim", "picanha", "patinho", "coxao", "salame", "calabresa"),
        "Laticínios": ("leite", "iogurte", "requeijao", "queijo", "margarina", "manteiga", "lactea", "lacteo", "coalhada"),
        "Padaria": ("pao", "bolo", "rosca", "sonho", "baguete", "rocambole", "panetone"),
        "Casa e higiene": ("detergente", "sabao", "amaciante", "shampoo", "condicionador", "fralda", "sabonete", "esponja", "inseticida", "papel higienico", "toalha umedecida", "lava roupa", "limpador"),
        "Casa e utilidades": ("copo descartavel", "papel aluminio", "forma descartavel", "triturador", "amassador"),
    }
    for category, keywords in groups.items():
        for keyword in keywords:
            normalized = unicodedata.normalize("NFKD", keyword)
            normalized = "".join(char for char in normalized if not unicodedata.combining(char))
            if (" " in normalized and normalized in value) or (" " not in normalized and normalized in words):
                return category
    produce = {"abobrinha", "berinjela", "cebola", "melao", "mamao", "pepino", "uva", "banana", "maca", "cenoura", "tomate", "batata", "abacate", "brocolis", "pera", "pessego", "limao", "melancia", "alface", "repolho", "mandioca", "alho", "beterraba", "couve", "salsa", "salsinha", "pimentao", "jilo", "quiabo", "abobora", "chuchu", "vagem", "morango", "cereja", "laranja"}
    packaged_food = {"suco", "cha", "refresco", "gelatina", "biscoito", "cerveja", "refrigerante", "kit", "sabor", "cappuccino", "cafe", "salgadinho", "bebida", "agua", "coco", "molho", "cereal", "calda", "enlatado", "congelado", "composto", "polpa", "bolacha", "snack", "wafer", "sorvete"}
    if words & produce and not words & packaged_food:
        return "Hortifruti"
    return "Mercearia"


def parse_offer(raw: dict[str, Any], city: str, source_url: str) -> dict[str, Any] | None:
    text = re.sub(r"\s+", " ", raw.get("text", "")).strip()
    product = re.sub(r"^⭐\s*Destaque\s*-?\d+%\s*", "", raw.get("product", "")).strip()
    product = re.sub(r"^-\d+%\s*", "", product).strip()
    product = re.sub(r"\s+", " ", product)
    prices = [number_br(x) for x in PRICE_RE.findall(text)]
    if not product or not prices:
        return None
    # The rendered card consistently lists the standard offer before the club price.
    # Retain only the first two distinct amounts and don't infer a discount otherwise.
    distinct: list[float] = []
    for value in prices:
        if not distinct or value != distinct[-1]:
            distinct.append(value)
    offer_price = distinct[0]
    club_price = distinct[1] if len(distinct) > 1 else None
    validity_match = re.search(r"(?:válid[oa]s?|até)\s*(\d{1,2}/\d{1,2}/\d{4})", text, re.I)
    validity = None
    if validity_match:
        try:
            validity = datetime.strptime(validity_match.group(1), "%d/%m/%Y").date().isoformat()
        except ValueError:
            pass
    return {
        "product": product,
        "price": offer_price,
        "clubPrice": club_price,
        "unit": "",
        "category": category_from_product(product),
        "store": "Iquegami",
        "city": city,
        "validTo": validity,
        "limitedByCpf": "CPF" in text.upper() or "QUANTIDADE LIMITADA" in text.upper(),
        "source": source_url,
        "collectedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def collect_city(page: Any, city: str, old_city: dict[str, Any] | None = None) -> dict[str, Any]:
    url = BASE.format(city)
    attempted_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result: dict[str, Any] = {
        "updatedAt": attempted_at,
        "lastAttemptAt": attempted_at,
        "source": url,
        "offers": [],
    }
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        page.locator("#grid").wait_for(timeout=45_000)
        try:
            page.locator("#grid > *").first.wait_for(timeout=20_000)
        except PlaywrightTimeoutError:
            pass

        # Ask the page to reveal every loaded item; cap loops in case the source changes.
        for _ in range(30):
            more = page.get_by_role("button", name=re.compile("Mostrar mais produtos", re.I))
            if more.count() == 0 or not more.first.is_visible():
                break
            before = page.locator("#grid > *").count()
            try:
                more.first.click(timeout=3_000)
            except PlaywrightTimeoutError:
                break
            page.wait_for_timeout(250)
            if page.locator("#grid > *").count() <= before:
                break

        cards = page.locator("#grid > *").evaluate_all("els => els.map(el => ({product: el.querySelector('img')?.alt || '', text: el.innerText || '', department: document.querySelector('#dept-sel option:checked')?.textContent || ''}))")
        offers = [item for card in cards if (item := parse_offer(card, city, url))]
        unique: dict[str, dict[str, Any]] = {}
        for item in offers:
            unique[(item["product"] + str(item["price"])).casefold()] = item
        result["offers"] = list(unique.values())
        result["count"] = len(result["offers"])
        result["stale"] = False
        if not result["offers"]:
            result["error"] = "A página carregou, mas o coletor não encontrou cards com preço reconhecível."
    except Exception as exc:  # Preserve successful city results and report a city-specific failure.
        # Keep last known cards during a temporary source outage; display them as stale.
        previous = old_city or {}
        result["offers"] = previous.get("offers", [])
        result["count"] = len(result["offers"])
        result["stale"] = bool(result["offers"])
        result["updatedAt"] = previous.get("updatedAt")
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Coleta ofertas do Iquegami por cidade.")
    parser.add_argument("--output", default="data/ofertas.json", help="Caminho para o JSON consumido pelo app")
    args = parser.parse_args()
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    old_document: dict[str, Any] = {}
    if output.exists():
        try:
            old_document = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            old_document = {}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(locale="pt-BR", timezone_id="America/Sao_Paulo")
        old_cities = old_document.get("cities", {})
        collected = {city: collect_city(page, city, old_cities.get(city)) for city in CITIES}
        browser.close()

    document = {
        "schemaVersion": 1,
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cities": collected,
    }
    temp = output.with_suffix(output.suffix + ".tmp")
    temp.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(output)
    counts = {city: data["count"] for city, data in collected.items()}
    print(json.dumps({"output": str(output), "counts": counts}, ensure_ascii=False))
    return 0 if any(counts.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
