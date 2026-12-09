#!/usr/bin/env python3
"""Baixa o PDF oficial e extrai candidatos de oferta; validação conservadora."""
from __future__ import annotations

import hashlib
import base64
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from database import init_db, normalize

CITY = "Bebedouro"
STORE = "Savegnago"
LANDING = "https://www.savegnago.com.br/jornal-de-ofertas/bebedouro"
BASE_PDF = "https://imagens.savegnagoonline.com.br/jornal-semanal-app/Bebedouro.pdf"
OUT_DIR = Path(__file__).resolve().parent / "data" / "encartes"
PRICE = re.compile(r"(?<!\d)(\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)")
VALIDITY = re.compile(r"Ofertas válidas de\s*(\d{1,2})\s*a\s*(\d{1,2})/(\d{1,2})/(\d{4})", re.I)


def get_pdf_url() -> str:
    response = requests.get(LANDING, timeout=40, headers={"User-Agent": "VantagemOffersBot/1.0"})
    response.raise_for_status()
    match = re.search(r"https?://imagens\.savegnagoonline\.com\.br/[^\"'<> ]+Bebedouro\.pdf", response.text, re.I)
    if match:
        return match.group(0).replace("&amp;", "&")
    match = re.search(r"(?:href|data-href)=[\"']([^\"']+Bebedouro\.pdf[^\"']*)", response.text, re.I)
    if match:
        return urljoin(LANDING, match.group(1))
    # The linked flyer on the official page currently follows this stable path.
    probe = requests.get(BASE_PDF, timeout=40, headers={"User-Agent": "VantagemOffersBot/1.0"}, stream=True)
    probe.raise_for_status()
    if "pdf" in probe.headers.get("content-type", "").casefold() or probe.url.lower().endswith(".pdf"):
        return probe.url
    raise RuntimeError("Não foi encontrado o PDF oficial de Bebedouro.")


def offer_blocks(page_text: str) -> list[dict]:
    lines = [re.sub(r"\s+", " ", s).strip() for s in page_text.splitlines()]
    lines = [x for x in lines if x]
    validity_match = VALIDITY.search(" ".join(lines))
    valid_from = valid_to = None
    if validity_match:
        day1, day2, month, year = map(int, validity_match.groups())
        valid_from = datetime(year, month, day1).date().isoformat()
        valid_to = datetime(year, month, day2).date().isoformat()
    found = []
    for i, line in enumerate(lines):
        price_matches = list(PRICE.finditer(line))
        if not price_matches:
            continue
        # PDF text ordering is often scrambled: use a small neighborhood, then
        # keep only candidates where product and price are spatially close.
        neighborhood = " ".join(lines[max(0, i - 3):min(len(lines), i + 4)])
        product_lines = [x for x in lines[max(0, i - 3):i + 1] if not PRICE.search(x) and not re.search(r"^(R\$|ofertas válidas|limite de|neste pacote|nesta embalagem)", x, re.I)]
        product = " ".join(product_lines).strip(" -·")
        if not product or len(product) < 4 or len(product) > 140:
            continue
        raw_price = price_matches[0].group(1)
        value = float(raw_price.replace(".", "").replace(",", "."))
        if value <= 0 or value > 5000:
            continue
        # Only promote high-confidence candidates: a nearby explicit R$ and
        # a product-like label. Rest enter the review queue.
        has_currency = bool(re.search(r"R\$", neighborhood, re.I))
        has_unit = bool(re.search(r"\b(?:kg|g|ml|l|unidade|unidades|d[uú]zia|cada)\b", product, re.I))
        confidence = 0.78 if has_currency and len(product.split()) >= 2 else 0.55
        found.append({"product": product, "price": value, "confidence": confidence, "valid_from": valid_from, "valid_to": valid_to, "raw": neighborhood})
    unique = {}
    for item in found:
        key = (normalize(item["product"]), item["price"])
        if key[0]:
            unique[key] = item
    return list(unique.values())


def extract_with_gemini(pdf_bytes: bytes) -> list[dict]:
    try:
        from server import read_gemini_key
        key, _ = read_gemini_key()
    except Exception:
        key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        return []
    model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    schema = {"type": "OBJECT", "properties": {"offers": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {"product": {"type": "STRING"}, "price": {"type": "NUMBER"}, "club_price": {"type": "NUMBER"}, "unit": {"type": "STRING"}, "valid_from": {"type": "STRING"}, "valid_to": {"type": "STRING"}, "limited_by_cpf": {"type": "BOOLEAN"}, "confidence": {"type": "NUMBER"}, "evidence": {"type": "STRING"}}, "required": ["product", "price", "unit", "valid_from", "valid_to", "limited_by_cpf", "confidence", "evidence"]}}}, "required": ["offers"]}
    prompt = "Leia visualmente todas as páginas deste encarte oficial do Savegnago em Bebedouro. Retorne cada oferta única como JSON no esquema indicado. Associe nome, preço e condição olhando o mesmo bloco visual; não junte produtos vizinhos. O preço deve ser o preço grande vigente; se houver preço clube ou promoção em selo, ponha club_price apenas quando estiver explicitamente identificado. Inclua unidade como kg, 500g ou 1L. Datas no formato YYYY-MM-DD. Se algum dado não puder ser associado com segurança, omita a oferta. confidence deve ser 0 a 1, baseada em leitura visual clara. evidence deve ser uma descrição curta do que aparece no próprio bloco. Não invente itens nem valores."
    response = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", headers={"x-goog-api-key": key}, json={"contents": [{"role": "user", "parts": [{"text": prompt}, {"inline_data": {"mime_type": "application/pdf", "data": base64.b64encode(pdf_bytes).decode("ascii")}}]}], "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": schema, "maxOutputTokens": 12000}}, timeout=120)
    response.raise_for_status()
    text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
    offers = json.loads(text).get("offers", [])
    valid = []
    for item in offers:
        name, price = str(item.get("product", "")).strip(), item.get("price")
        if not name or len(name) > 140 or not isinstance(price, (float, int)) or not 0 < price <= 5000:
            continue
        confidence = max(0.0, min(1.0, float(item.get("confidence", 0))))
        item["product"], item["price"], item["confidence"] = name, float(price), confidence
        valid.append(item)
    return valid


def main() -> int:
    url = get_pdf_url()
    response = requests.get(url, timeout=60, headers={"User-Agent": "VantagemOffersBot/1.0"})
    response.raise_for_status()
    if not response.content.startswith(b"%PDF-"):
        raise RuntimeError("A fonte oficial não retornou um PDF válido.")
    digest = hashlib.sha256(response.content).hexdigest()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"savegnago-bebedouro-{digest[:12]}.pdf"
    path.write_bytes(response.content)
    with init_db() as db:
        previous = db.execute("SELECT id,status FROM flyer_runs WHERE store=? AND city=? AND sha256=?", (STORE, CITY, digest)).fetchone()
        if previous and previous["status"] == "imported":
            print("PDF sem mudanças; ofertas deste encarte já estão no banco.")
            return 0
    candidates = extract_with_gemini(response.content)
    if not candidates:
        note = "Nenhuma oferta passou pela extração/validação Gemini." if os.environ.get("GEMINI_API_KEY") else "Extração visual aguardando GEMINI_API_KEY."
        print(f"PDF oficial baixado e arquivado; {note} Nenhum preço possivelmente incorreto foi cadastrado.")
        with init_db() as db:
            db.execute("INSERT INTO flyer_runs(store,city,source,sha256,status,created_at,error) VALUES(?,?,?,?,?,?,?) ON CONFLICT(store,city,sha256) DO UPDATE SET status='needs_ai',created_at=excluded.created_at,error=excluded.error", (STORE, CITY, url, digest, "needs_ai", datetime.now(timezone.utc).isoformat(timespec="seconds"), note))
            db.commit()
        return 0
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    approved = review = 0
    with init_db() as db:
        if previous:
            run_id = previous["id"]
            db.execute("UPDATE flyer_runs SET status='imported',valid_from=?,valid_to=?,error=NULL,created_at=? WHERE id=?", (candidates[0].get("valid_from") or None, candidates[0].get("valid_to") or None, created, run_id))
        else:
            cur = db.execute("INSERT INTO flyer_runs(store,city,source,sha256,valid_from,valid_to,status,created_at) VALUES(?,?,?,?,?,?,?,?)", (STORE, CITY, url, digest, candidates[0].get("valid_from") or None, candidates[0].get("valid_to") or None, "imported", created))
            run_id = cur.lastrowid
        for item in candidates:
            # Even clear model reads wait for approval before comparison/alerts.
            db.execute("""INSERT OR IGNORE INTO offers(store,city,product,normalized_product,price,club_price,unit,category,valid_from,valid_to,limited_by_cpf,source,confidence,status,review_reason,extracted_text,collected_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (STORE, CITY, item["product"], normalize(item["product"]), item["price"], item.get("club_price"), item.get("unit", ""), "Mercearia", item.get("valid_from") or None, item.get("valid_to") or None, int(bool(item.get("limited_by_cpf"))), url, item["confidence"], "review", "Extração visual do Gemini aguardando aprovação humana.", item.get("evidence", ""), created))
            review += db.execute("SELECT changes()").fetchone()[0]
        db.execute("UPDATE flyer_runs SET offer_count=? WHERE id=?", (review, run_id))
        db.commit()
    print(f"{CITY}: {review} ofertas candidatas guardadas para revisão; arquivo {path}; PDF {digest[:12]}.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"Erro ao importar PDF do Savegnago: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
