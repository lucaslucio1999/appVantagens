#!/usr/bin/env python3
"""Classifica ofertas por descrição, usando regras locais e Gemini como apoio."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

import requests

from database import init_db, normalize

CATEGORIES = (
    "Hortifruti",
    "Carnes e frios",
    "Laticínios",
    "Padaria",
    "Bebidas",
    "Mercearia",
    "Limpeza",
    "Higiene e beleza",
    "Casa e utilidades",
    "Bebês",
    "Pet shop",
    "Outros",
)

RULES = (
    ("Pet shop", ("racao", "petisco para cao", "petisco para gato", "areia higienica", "shampoo pet", "coleira", "tapete higienico")),
    ("Bebês", ("fralda", "lenço umedecido", "lenco umedecido", "formula infantil", "leite infantil", "papinha", "mamadeira", "chupeta")),
    ("Limpeza", ("detergente", "agua sanitaria", "desinfetante", "amaciante", "sabao em po", "lava roupas", "lava-roupas", "limpador", "multiuso", "esponja", "alvejante", "desengordurante", "lustra moveis", "inseticida", "saco para lixo", "saco de lixo")),
    ("Higiene e beleza", ("shampoo", "xampu", "condicionador", "sabonete", "creme dental", "pasta de dente", "escova dental", "desodorante", "absorvente", "papel higienico", "cotonete", "protetor solar", "perfume", "maquiagem", "fralda geriatrica", "fio dental", "hidratante")),
    ("Casa e utilidades", ("papel aluminio", "filme pvc", "copo descartavel", "prato descartavel", "guardanapo", "vela", "pilha", "lampada", "panela", "pote plastico", "utensilio", "toalha de papel")),
    ("Carnes e frios", ("carne", "frango", "linguica", "linguiça", "bacon", "presunto", "mortadela", "salsicha", "peixe", "tilapia", "costela", "pernil", "sassami", "suino", "bovino", "bisteca", "picanha", "patinho", "salame", "calabresa", "hamburguer", "carne moida")),
    ("Laticínios", ("leite", "iogurte", "requeijao", "queijo", "margarina", "manteiga", "coalhada", "creme de leite", "leite condensado", "bebida lactea")),
    ("Padaria", ("pao", "bolo", "rosca", "sonho", "baguete", "rocambole", "panetone", "pao de queijo", "massa de pastel")),
    ("Hortifruti", ("abobrinha", "berinjela", "cebola", "melao", "mamao", "pepino", "uva", "banana", "maca", "cenoura", "tomate", "batata", "abacate", "brocolis", "pera", "pessego", "limao", "melancia", "alface", "repolho", "mandioca", "alho", "beterraba", "couve", "salsa", "salsinha", "pimentao", "jilo", "quiabo", "abobora", "chuchu", "vagem", "morango", "cereja", "laranja", "maçã", "maça", "mamão", "limão", "pêssego", "pimentão", "abacaxi", "mexerica", "tangerina", "maço de")),
    ("Bebidas", ("refrigerante", "suco", "cerveja", "agua mineral", "energetico", "isotonico", "vinho", "vodka", "whisky", "cachaça", "cachaca", "cha gelado", "refresco", "agua de coco")),
    ("Mercearia", ("arroz", "feijao", "acucar", "açucar", "macarrao", "farinha", "oleo", "azeite", "cafe", "café", "biscoito", "bolacha", "molho", "extrato de tomate", "enlatado", "milho", "ervilha", "farofa", "sal", "tempero", "cereal", "aveia", "granola", "gelatina", "chocolate", "doce", "geleia", "massa", "fuba", "pipoca", "maionese", "ketchup", "mostarda", "vinagre", "leite de coco", "conserva", "azeitona", "farinha de trigo")),
)


def classify_product(product: str) -> str:
    normalized = f" {normalize(product)} "
    for category, keywords in RULES:
        for keyword in keywords:
            key = f" {normalize(keyword)} "
            if key.strip() and key in normalized:
                return category
    return "Outros"


def _gemini_key() -> str:
    try:
        from server import read_gemini_key
        key, _ = read_gemini_key()
        return key
    except Exception:
        return os.environ.get("GEMINI_API_KEY", "")


def _classify_with_gemini(products: list[str], key: str) -> dict[str, str]:
    if not products or not key:
        return {}
    model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    prompt = (
        "Classifique cada produto de supermercado pela descrição, usando apenas uma destas categorias: "
        + ", ".join(CATEGORIES[:-1])
        + ", Outros. Escolha a categoria mais específica que a descrição permite. Não invente dados. "
        "Responda somente JSON no formato {\"items\":[{\"product\":\"descrição exata\",\"category\":\"categoria\"}]}. Produtos: "
        + json.dumps(products, ensure_ascii=False)
    )
    response = requests.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
        json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "maxOutputTokens": 1600, "responseMimeType": "application/json"},
        },
        timeout=40,
    )
    response.raise_for_status()
    raw = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            raise ValueError("Gemini retornou classificação fora do formato JSON esperado")
        data = json.loads(match.group(0))
    items = data.get("items", []) if isinstance(data, dict) else []
    valid = {normalize(name): category for name, category in ((item.get("product"), item.get("category")) for item in items if isinstance(item, dict)) if name and category in CATEGORIES}
    return valid


def classify_current_offers() -> dict[str, int]:
    """Aplica cache/regras a todas as ofertas atuais e classifica dúvidas em lote."""
    with init_db() as db:
        products = db.execute("SELECT normalized_product,product FROM offers WHERE status='approved' GROUP BY normalized_product ORDER BY product").fetchall()
        cached = {row["normalized_product"]: row["category"] for row in db.execute("SELECT normalized_product,category FROM product_categories")}

    categories = {row["normalized_product"]: cached.get(row["normalized_product"]) or classify_product(row["product"]) for row in products}
    unknown = [row for row in products if row["normalized_product"] not in cached and categories[row["normalized_product"]] == "Outros"]
    queued = unknown[:80]
    classified_count = 0
    if queued:
        key = _gemini_key()
        if key:
            try:
                names_by_normalized = {row["normalized_product"]: row["product"] for row in queued}
                ai_categories = _classify_with_gemini(list(names_by_normalized.values()), key)
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                with init_db() as db:
                    for normalized, product in names_by_normalized.items():
                        category = ai_categories.get(normalize(product))
                        if category:
                            db.execute("INSERT INTO product_categories(normalized_product,product,category,source,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(normalized_product) DO UPDATE SET product=excluded.product,category=excluded.category,source=excluded.source,updated_at=excluded.updated_at", (normalized, product, category, "gemini", now))
                            categories[normalized] = category
                            classified_count += 1
                    db.commit()
            except Exception as exc:
                print(f"Classificação Gemini não disponível; usando regras locais: {type(exc).__name__}: {exc}")

    with init_db() as db:
        db.executemany("UPDATE offers SET category=? WHERE normalized_product=? AND status IN ('approved','expired')", [(category, normalized) for normalized, category in categories.items()])
        db.commit()
    return {"products": len(products), "gemini": classified_count, "pending": max(0, len(unknown) - len(queued))}
