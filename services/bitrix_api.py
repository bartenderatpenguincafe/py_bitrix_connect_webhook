from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Text
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
from b24pysdk import BitrixWebhook, Client


@dataclass
class BitrixCfg:
    domain: str
    user_id: int
    webhook_key: str


class BitrixAPI:
    def __init__(self, cfg: BitrixCfg, prefer_version: int = 2):
        # cfg.domain ожидаем без https://, но на всякий случай чистим
        domain = str(cfg.domain).strip().replace("https://", "").replace("http://", "").strip("/")
        token = BitrixWebhook(domain=domain, auth_token=f"{cfg.user_id}/{cfg.webhook_key}")
        self.client = Client(token, prefer_version=prefer_version)

        # Вот это нам нужно для “универсальных” REST-вызовов вне обёрток SDK
        self.rest_base = f"https://{domain}/rest/{cfg.user_id}/{cfg.webhook_key}/"

    @staticmethod
    def _pick_list(res: Any) -> list[dict]:
        # b24pysdk часто возвращает {"items":[...]} / {"types":[...]} либо просто list
        if isinstance(res, list):
            return [x for x in res if isinstance(x, dict)]
        if isinstance(res, dict):
            for k in ("items", "types", "result"):
                v = res.get(k)
                if isinstance(v, list):
                    return [x for x in v if isinstance(x, dict)]
        return []

    def find_entity_type_id(self, smart_process_title: str) -> int:
        # ВАЖНО: у type.list нет select=
        req = self.client.crm.type.list()
        res = req.result
        types = self._pick_list(res)

        target = smart_process_title.strip().lower()

        # точное совпадение по title/code
        for t in types:
            for k in ("title", "code"):
                v = t.get(k)
                if isinstance(v, str) and v.strip().lower() == target:
                    et = t.get("entityTypeId")
                    if isinstance(et, int):
                        return et

        # contains (на случай "Test (1)")
        for t in types:
            v = t.get("title")
            if isinstance(v, str) and target in v.strip().lower():
                et = t.get("entityTypeId")
                if isinstance(et, int):
                    return et

        raise RuntimeError(f"Не нашёл smart process '{smart_process_title}' в crm.type.list")

    def find_item_id_by_title(self, entity_type_id: int, item_title: str) -> int:
        req = self.client.crm.item.list(
            entity_type_id=entity_type_id,
            filter={"title": item_title},
            select=["id", "title"],
        )
        res = req.result
        items = self._pick_list(res)
        if not items:
            raise RuntimeError(f"Не нашёл item '{item_title}' в entityTypeId={entity_type_id}")
        item_id = items[0].get("id")
        if not isinstance(item_id, int):
            raise RuntimeError("crm.item.list вернул item без int id")
        return item_id

    def get_fields(self, entity_type_id: int, use_original_uf_names: bool = True) -> Dict[str, dict]:
        req = self.client.crm.item.fields(
            entity_type_id=entity_type_id,
            use_original_uf_names=use_original_uf_names,
        )
        res = req.result
        if isinstance(res, dict) and isinstance(res.get("fields"), dict):
            return res["fields"]
        if isinstance(res, dict):
            return res
        return {}

    def resolve_field_key(self, entity_type_id: int, hint: str) -> str:
        fields = self.get_fields(entity_type_id, use_original_uf_names=True)
        hint_l = hint.strip().lower()

        # 1) прямое совпадение ключа
        for key in fields.keys():
            if isinstance(key, str) and key.lower() == hint_l:
                return key

        # 2) совпадение по label
        label_keys = ("title", "formLabel", "listLabel", "filterLabel")
        for key, meta in fields.items():
            if not isinstance(key, str) or not isinstance(meta, dict):
                continue
            for lk in label_keys:
                lv = meta.get(lk)
                if isinstance(lv, str) and lv.strip().lower() == hint_l:
                    return key

        # 3) contains по label
        for key, meta in fields.items():
            if not isinstance(key, str) or not isinstance(meta, dict):
                continue
            for lk in label_keys:
                lv = meta.get(lk)
                if isinstance(lv, str) and hint_l in lv.strip().lower():
                    return key

        raise RuntimeError(
            f"Не смог сопоставить поле '{hint}'. Нужен реальный UF_* ключ из crm.item.fields."
        )

    def upload_file_to_item(self, entity_type_id: int, item_id: int, field_key: str, file_path: Path) -> Any:
        b64 = base64.b64encode(file_path.read_bytes()).decode("ascii")
        fields = {field_key: [file_path.name, b64]}

        req = self.client.crm.item.update(
            item_id,
            fields,
            entity_type_id=entity_type_id,
            use_original_uf_names=True,
        )
        return req.result
    
    def _rest_call(self, method: str, params: dict) -> any:
        """
        Универсальный вызов REST по webhook-URL, чтобы не упираться в неполные обёртки b24pysdk.
        """
        # domain в cfg уже без https://
        url = f"{self.rest_base}{method}.json"

        data = urlencode(params, doseq=True).encode("utf-8")
        req = Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=utf-8")

        with urlopen(req, timeout=20) as r:
            payload = json.loads(r.read().decode("utf-8", errors="replace"))

        if "error" in payload:
            raise RuntimeError(f"Bitrix error={payload.get('error')}, desc={payload.get('error_description')}")
        return payload.get("result")


    def get_item_stage_and_category(self, entity_type_id: int, item_id: int) -> tuple[str, int]:
        # crm.item.get возвращает item с полями, включая stageId/categoryId :contentReference[oaicite:2]{index=2}
        res = self._rest_call("crm.item.get", {"entityTypeId": entity_type_id, "id": item_id})
        item = res.get("item", res) if isinstance(res, dict) else {}
        stage_id = item.get("stageId")
        category_id = item.get("categoryId", 0)

        if not isinstance(stage_id, str) or not stage_id:
            raise RuntimeError("Не получил stageId из crm.item.get")
        if not isinstance(category_id, int):
            category_id = int(category_id)

        return stage_id, category_id


    def list_stages(self, entity_type_id: int, category_id: int) -> list[dict]:
        # Стадии SPA лежат в справочнике статусов:
        # ENTITY_ID = DYNAMIC_{entityTypeId}_STAGE_{categoryId} :contentReference[oaicite:3]{index=3}
        entity_id = f"DYNAMIC_{entity_type_id}_STAGE_{category_id}"
        res = self._rest_call(
            "crm.status.list",
            {
                "filter[ENTITY_ID]": entity_id,
                "order[SORT]": "ASC",
            },
        )
        return res if isinstance(res, list) else []


    def advance_to_next_stage(self, entity_type_id: int, item_id: int) -> dict:
        """
        Двигаем элемент на следующую стадию по SORT.
        Обновление делаем через crm.item.update (stageId — стандартное поле элемента). :contentReference[oaicite:4]{index=4}
        """
        current_stage_id, category_id = self.get_item_stage_and_category(entity_type_id, item_id)
        stages = self.list_stages(entity_type_id, category_id)

        if not stages:
            raise RuntimeError("crm.status.list вернул пусто — нет стадий?")

        # у статусов обычно есть STATUS_ID и SORT :contentReference[oaicite:5]{index=5}
        def _sort_key(s: dict) -> int:
            try:
                return int(s.get("SORT", 0))
            except Exception:
                return 0

        stages_sorted = sorted(stages, key=_sort_key)

        idx = None
        for i, s in enumerate(stages_sorted):
            if str(s.get("STATUS_ID", "")) == current_stage_id:
                idx = i
                break

        if idx is None:
            raise RuntimeError(f"Текущая стадия {current_stage_id} не найдена в списке статусов")

        if idx + 1 >= len(stages_sorted):
            return {"moved": False, "reason": "already_last", "stageId": current_stage_id}

        next_stage_id = str(stages_sorted[idx + 1].get("STATUS_ID", ""))
        if not next_stage_id:
            raise RuntimeError("Следующая стадия без STATUS_ID")

        # update через b24pysdk (у тебя сигнатура уже известна)
        req = self.client.crm.item.update(
            item_id,
            {"stageId": next_stage_id},
            entity_type_id=entity_type_id,
            use_original_uf_names=True,
        )
        _ = req.result

        return {"moved": True, "from": current_stage_id, "to": next_stage_id, "categoryId": category_id}