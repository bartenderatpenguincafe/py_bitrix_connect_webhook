from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from services.bitrix_api import BitrixAPI, BitrixCfg


BASE_DIR = Path(__file__).resolve().parent
RES_DIR = BASE_DIR / "resources"
CFG_PATH = RES_DIR / "bitrix.json"
LOG_DIR = BASE_DIR / "logs"


def load_cfg() -> dict:
    if not CFG_PATH.exists():
        raise RuntimeError(f"Нет конфигурации: {CFG_PATH}")
    return json.loads(CFG_PATH.read_text(encoding="utf-8"))


def save_cfg(cfg: dict) -> None:
    RES_DIR.mkdir(parents=True, exist_ok=True)
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def make_report(block_dec: str, sw_dec: str) -> Path:
    """
    Формат: time;date;block_dec;sw_dec
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    dt = datetime.now()
    time_str = dt.strftime("%H:%M:%S")
    date_str = dt.strftime("%Y-%m-%d")
    content = f"{time_str};{date_str};{block_dec};{sw_dec}\n"

    name = f"prog_{date_str}_{time_str.replace(':','-')}_blk{block_dec}_sw{sw_dec}.txt"
    path = LOG_DIR / name
    path.write_text(content, encoding="utf-8")
    return path


def cmd_probe() -> None:
    cfg = load_cfg()

    api = BitrixAPI(
        BitrixCfg(
            domain=cfg["domain"],
            user_id=int(cfg["user_id"]),
            webhook_key=cfg["webhook_key"],
        )
    )

    # 1) entityTypeId
    entity_type_id = cfg.get("cache", {}).get("entityTypeId")
    if not isinstance(entity_type_id, int):
        entity_type_id = api.find_entity_type_id(cfg["smart_process_title"])
        cfg.setdefault("cache", {})["entityTypeId"] = entity_type_id
        save_cfg(cfg)

    # 2) itemId
    item_id = cfg.get("cache", {}).get("itemId")
    if not isinstance(item_id, int):
        item_id = api.find_item_id_by_title(entity_type_id, cfg["item_title"])
        cfg.setdefault("cache", {})["itemId"] = item_id
        save_cfg(cfg)

    # 3) fields + подсветка кандидатов
    fields = api.get_fields(entity_type_id)
    hint = str(cfg.get("file_field_hint", "COMP"))
    hint_l = hint.lower()

    print(f"\n[OK] entityTypeId = {entity_type_id}")
    print(f"[OK] itemId      = {item_id}")
    print("\nПоля-кандидаты под COMP (ищу по label/ключу):")

    hits = []
    for key, meta in fields.items():
        if not isinstance(key, str) or not isinstance(meta, dict):
            continue
        labels = [
            str(meta.get("title", "")),
            str(meta.get("formLabel", "")),
            str(meta.get("listLabel", "")),
            str(meta.get("filterLabel", "")),
        ]
        blob = " | ".join(labels).lower()
        if hint_l in key.lower() or hint_l in blob or "результ" in blob:
            hits.append((key, labels, meta.get("type")))

    if not hits:
        print("  (ничего не нашёл — возможно hint неверный, или поле называется иначе)")
    else:
        for key, labels, ftype in hits[:30]:
            print(f"  - key={key}  type={ftype}  labels={labels}")

    # 4) попробуем сразу резолв ключ
    try:
        field_key = api.resolve_field_key(entity_type_id, hint)
        print(f"\n[OK] resolve_field_key('{hint}') -> {field_key}")
        cfg.setdefault("cache", {})["fileFieldKey"] = field_key
        save_cfg(cfg)
    except Exception as e:
        print(f"\n[WARN] Не удалось однозначно определить ключ поля по '{hint}': {e}")
        print("      Выход: возьми key из списка выше и впиши в cache.fileFieldKey вручную.")


def cmd_upload(block_dec: str, sw_dec: str) -> None:
    cfg = load_cfg()

    api = BitrixAPI(
        BitrixCfg(
            domain=cfg["domain"],
            user_id=int(cfg["user_id"]),
            webhook_key=cfg["webhook_key"],
        )
    )

    cache = cfg.setdefault("cache", {})

    entity_type_id = cache.get("entityTypeId")
    if not isinstance(entity_type_id, int):
        entity_type_id = api.find_entity_type_id(cfg["smart_process_title"])
        cache["entityTypeId"] = entity_type_id

    item_id = cache.get("itemId")
    if not isinstance(item_id, int):
        item_id = api.find_item_id_by_title(entity_type_id, cfg["item_title"])
        cache["itemId"] = item_id

    field_key = cache.get("fileFieldKey")
    if not isinstance(field_key, str) or not field_key.strip():
        field_key = api.resolve_field_key(entity_type_id, cfg.get("file_field_hint", "COMP"))
        cache["fileFieldKey"] = field_key

    save_cfg(cfg)

    report_path = make_report(block_dec=block_dec, sw_dec=sw_dec)
    print(f"[INFO] report: {report_path}")

    res = api.upload_file_to_item(entity_type_id, item_id, field_key, report_path)
    print("[OK] upload result:", res)
    move = api.advance_to_next_stage(entity_type_id, item_id)
    print("[OK] stage move:", move)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Bitrix24 test connector: probe fields & upload report to COMP",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("probe", help="Найти entityTypeId/itemId и подсветить поля под COMP")

    up = sub.add_parser("upload", help="Сгенерировать отчёт и прикрепить его в COMP")
    up.add_argument("--block", required=True, help="децимальный номер блока")
    up.add_argument("--sw", required=True, help="децимальный номер ПО")

    return p


def main() -> None:
    args = build_parser().parse_args()
    if args.cmd == "probe":
        cmd_probe()
    elif args.cmd == "upload":
        cmd_upload(block_dec=args.block, sw_dec=args.sw)
    else:
        raise SystemExit("unknown command")


if __name__ == "__main__":
    main()