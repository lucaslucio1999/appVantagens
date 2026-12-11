#!/usr/bin/env python3
"""Atualiza ofertas de todos os mercados cadastrados no SQLite."""
from __future__ import annotations

import json
import hashlib
import subprocess
import sys
from pathlib import Path

from database import init_db, migrate_json, record_current_price_snapshot
from classificacao import classify_current_offers

ROOT = Path(__file__).resolve().parent


def current_offer_snapshot() -> str:
    with init_db() as db:
        rows = db.execute("SELECT store,city,normalized_product,price,club_price,list_price,unit,valid_from,valid_to,limited_by_cpf FROM offers WHERE status='approved' AND (valid_to IS NULL OR valid_to>=date('now')) ORDER BY store,city,normalized_product,price").fetchall()
    payload = [tuple(row) for row in rows]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def get_state(db, key: str) -> str | None:
    row = db.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_state(db, key: str, value: str) -> None:
    db.execute("INSERT INTO app_state(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (key, value))


def analyze_new_snapshot() -> None:
    from server import matching_prices, read_gemini_key, send_push
    from analise import analyze_and_save

    snapshot_hash = current_offer_snapshot()
    with init_db() as db:
        last_analysis = get_state(db, "last_analysis_snapshot")
        last_notification = get_state(db, "last_notification_snapshot")
    if snapshot_hash != last_analysis:
        key, _ = read_gemini_key()
        if not key:
            print("Ofertas atualizadas; análise Gemini aguardando configuração da chave.")
            return
        pairs = matching_prices()
        if not pairs:
            with init_db() as db:
                set_state(db, "last_analysis_snapshot", snapshot_hash)
                db.commit()
            print("Ofertas atualizadas; não há pares equivalentes para análise.")
            return
        summary = analyze_and_save(pairs, snapshot_hash=snapshot_hash)
        with init_db() as db:
            set_state(db, "last_analysis_snapshot", snapshot_hash)
            db.commit()
        print("Nova análise Gemini gravada.")
    else:
        with init_db() as db:
            row = db.execute("SELECT summary FROM analysis_runs WHERE snapshot_hash=?", (snapshot_hash,)).fetchone()
        summary = row["summary"] if row else None

    if not summary or snapshot_hash == last_notification:
        return
    with init_db() as db:
        user_ids = [row["id"] for row in db.execute("SELECT id FROM users WHERE push_enabled=1")]
    try:
        delivered = send_push(summary, user_ids=user_ids)
    except Exception as exc:
        print(f"Análise disponível; aviso push não enviado: {type(exc).__name__}: {exc}", file=sys.stderr)
        return
    with init_db() as db:
        set_state(db, "last_notification_snapshot", snapshot_hash)
        db.commit()
    print(f"Aviso da nova análise processado para {delivered} aparelho(s).")


def notify_price_changes(changes: list[dict]) -> None:
    if not changes:
        return
    from server import send_push

    # Alertas de favoritos: apenas usuários que acompanham aquele produto recebem
    # a relação completa de preços ativos entre os mercados da mesma cidade.
    favorites_to_notify = {(change["city"], change.get("normalized_product")) for change in changes if change.get("normalized_product")}
    for city, normalized in favorites_to_notify:
        with init_db() as db:
            user_ids = [row["user_id"] for row in db.execute("SELECT DISTINCT f.user_id FROM favorite_products f JOIN users u ON u.id=f.user_id WHERE f.city=? AND f.normalized_product=? AND u.push_enabled=1 AND EXISTS(SELECT 1 FROM push_subscriptions p WHERE p.user_id=u.id)", (city, normalized))]
            favorite = db.execute("SELECT product FROM favorite_products WHERE city=? AND normalized_product=? LIMIT 1", (city, normalized)).fetchone()
            prices = db.execute("SELECT store,price,club_price FROM offers WHERE city=? AND normalized_product=? AND status='approved' AND (valid_to IS NULL OR valid_to>=date('now')) ORDER BY store", (city, normalized)).fetchall()
        if user_ids and favorite:
            price_text = "; ".join(f"{row['store']} R$ {row['price']:.2f}" + (f" (clube R$ {row['club_price']:.2f})" if row["club_price"] is not None else "") for row in prices)
            try:
                sent = send_push(f"{favorite['product']} · {city}: {price_text or 'sem oferta ativa no momento'}", user_ids=list(set(user_ids)))
                print(f"Alerta do favorito {favorite['product']} enviado a {sent} aparelho(s).")
            except Exception as exc:
                print(f"Alerta do favorito {favorite['product']} não enviado: {type(exc).__name__}: {exc}", file=sys.stderr)

    by_city: dict[str, list[dict]] = {}
    for change in changes:
        by_city.setdefault(change["city"], []).append(change)
    with init_db() as db:
        recipients = {row["city"]: [item["id"] for item in db.execute("SELECT id FROM users WHERE city=? AND push_enabled=1 AND EXISTS(SELECT 1 FROM push_subscriptions p WHERE p.user_id=users.id)", (row["city"],))] for row in db.execute("SELECT DISTINCT city FROM users WHERE push_enabled=1")}
    for city, items in by_city.items():
        user_ids = recipients.get(city, [])
        if not user_ids:
            continue
        lines = []
        for item in items[:5]:
            old, new = item["old_price"], item["price"]
            if item.get("new_offer"):
                continue
            if old is not None and old != new:
                direction = "subiu" if new > old else "caiu"
                percent = abs((new - old) / old * 100) if old else 0
                lines.append(f"{item['product']} preço {direction} {percent:.0f}% (R$ {old:.2f} → R$ {new:.2f})")
            old_club, new_club = item["old_club_price"], item["club_price"]
            if old_club != new_club:
                if old_club is None or new_club is None:
                    lines.append(f"{item['product']} teve mudança no preço de clube")
                else:
                    direction = "subiu" if new_club > old_club else "caiu"
                    percent = abs((new_club - old_club) / old_club * 100) if old_club else 0
                    lines.append(f"{item['product']} preço de clube {direction} {percent:.0f}% (R$ {old_club:.2f} → R$ {new_club:.2f})")
        if not lines:
            continue
        try:
            sent = send_push("; ".join(lines), user_ids=user_ids)
            print(f"Aviso de variação de preço enviado para {sent} aparelho(s) em {city}.")
        except Exception as exc:
            print(f"Variação de preço registrada; push indisponível em {city}: {type(exc).__name__}: {exc}", file=sys.stderr)


def main() -> int:
    with init_db() as db:
        migrated = migrate_json(db)
        print(f"Migração do JSON: {migrated} ofertas novas.")
    collector = subprocess.run([sys.executable, str(ROOT / "coletar_ofertas.py"), "--output", str(ROOT / "data" / "ofertas.json")], cwd=ROOT)
    if collector.returncode:
        print("Coleta Iquegami falhou; as últimas ofertas continuam no banco.", file=sys.stderr)
    with (ROOT / "data" / "ofertas.json").open(encoding="utf-8") as f:
        doc = json.load(f)
    with init_db() as db:
        for city, entry in doc.get("cities", {}).items():
            if entry.get("error"):
                print(f"Iquegami/{city}: {entry['error']}", file=sys.stderr)
                continue
            # A coleta bem-sucedida substitui a fotografia do encarte atual,
            # mantendo versões passadas para histórico.
            source = entry.get("source", "")
            db.execute("UPDATE offers SET status='expired' WHERE store='Iquegami' AND city=? AND status='approved' AND source=?", (city, source))
            for item in entry.get("offers", []):
                product = item["product"].strip()
                from database import normalize
                db.execute("""INSERT INTO offers(store,city,product,normalized_product,price,club_price,unit,category,valid_to,limited_by_cpf,source,confidence,status,collected_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(store,city,normalized_product,price,source) DO UPDATE SET club_price=excluded.club_price,category=excluded.category,valid_to=excluded.valid_to,limited_by_cpf=excluded.limited_by_cpf,collected_at=excluded.collected_at,status='approved'""", ("Iquegami", city, product, normalize(product), item["price"], item.get("clubPrice"), item.get("unit", ""), item.get("category", "Mercearia"), item.get("validTo"), int(bool(item.get("limitedByCpf"))), source, 1.0, "approved", item.get("collectedAt", entry.get("updatedAt", ""))))
        db.commit()
    site = subprocess.run([sys.executable, str(ROOT / "coletar_savegnago_site.py")], cwd=ROOT)
    if site.returncode:
        print("Savegnago: coleta do catálogo online falhou; mantém-se a fotografia anterior.", file=sys.stderr)
    try:
        classification = classify_current_offers()
        print(f"Categorias atualizadas: {classification['products']} produtos; {classification['gemini']} classificados pelo Gemini; {classification['pending']} aguardando próxima coleta.")
    except Exception as exc:
        print(f"Classificação de produtos não concluída: {type(exc).__name__}: {exc}", file=sys.stderr)
    with init_db() as db:
        price_changes = record_current_price_snapshot(db)
        db.commit()
    if price_changes:
        print(f"Histórico atualizado; {len(price_changes)} variação(ões) de preço detectada(s).")
        notify_price_changes(price_changes)
    try:
        analyze_new_snapshot()
    except Exception as exc:
        print(f"Análise/notificação não executada: {type(exc).__name__}: {exc}", file=sys.stderr)
    with init_db() as db:
        rows = db.execute("SELECT store,city,status,count(*) AS total FROM offers GROUP BY store,city,status ORDER BY store,city,status").fetchall()
    print("Banco atualizado:", "; ".join(f"{r['store']}/{r['city']} {r['status']}: {r['total']}" for r in rows))
    return 0 if collector.returncode == 0 else collector.returncode


if __name__ == "__main__":
    sys.exit(main())
