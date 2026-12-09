#!/usr/bin/env python3
"""Compara somente preços aprovados e pede ao Gemini um resumo, sem alterar dados."""
from __future__ import annotations

import json
import hashlib
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from database import init_db

MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")


def analyze_and_save(pairs: list[dict], snapshot_hash: str | None = None) -> str:
    try:
        from server import read_gemini_key
        key, _ = read_gemini_key()
    except Exception:
        key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        raise RuntimeError("GEMINI_API_KEY não configurada")
    if not pairs:
        raise RuntimeError("Ainda não há ofertas aprovadas e equivalentes para comparar")
    input_json = json.dumps(pairs, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    snapshot_hash = snapshot_hash or hashlib.sha256(input_json.encode("utf-8")).hexdigest()
    with init_db() as db:
        previous = db.execute("SELECT summary FROM analysis_runs WHERE snapshot_hash=?", (snapshot_hash,)).fetchone()
        if previous:
            return previous["summary"]
    payload = {
        "contents": [{"role": "user", "parts": [{"text": "Analise estas comparações reais de preços de supermercados em Bebedouro. prices contém preço de oferta normal; club_prices só pode ser usado com aviso explícito de que exige cadastro; list_prices é preço de tabela para contexto e não deve ser apresentado como preço atual. Use somente os valores fornecidos. Não estime descontos, não suponha que produtos de tamanhos diferentes sejam iguais. Liste as vantagens aparentes, economia apenas entre preços comparáveis, e ressalvas sobre clube/unidade. Se os dados não comprovarem vantagem, diga isso. Responda em português simples, com no máximo 5 tópicos. Dados: " + json.dumps(pairs[:80], ensure_ascii=False)}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 400},
    }
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    response = requests.post(endpoint, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, json=payload, timeout=45)
    response.raise_for_status()
    body = response.json()
    summary = body["candidates"][0]["content"]["parts"][0]["text"].strip()
    try:
        now = datetime.now(ZoneInfo("America/Sao_Paulo"))
    except ZoneInfoNotFoundError:
        # Python no Windows pode não ter tzdata instalado. São Paulo usa UTC-3.
        now = datetime.now(timezone(timedelta(hours=-3)))
    date = now.date().isoformat()
    with init_db() as db:
        db.execute("INSERT INTO daily_analysis(analysis_date,model,input_json,summary,created_at) VALUES(?,?,?,?,datetime('now')) ON CONFLICT(analysis_date) DO UPDATE SET model=excluded.model,input_json=excluded.input_json,summary=excluded.summary,created_at=excluded.created_at", (date, MODEL, input_json, summary))
        db.execute("INSERT OR IGNORE INTO analysis_runs(created_at,model,snapshot_hash,input_json,summary) VALUES(datetime('now'),?,?,?,?)", (MODEL, snapshot_hash, input_json, summary))
        db.commit()
    return summary


if __name__ == "__main__":
    from server import matching_prices, send_push
    print(analyze_and_save(matching_prices()))
