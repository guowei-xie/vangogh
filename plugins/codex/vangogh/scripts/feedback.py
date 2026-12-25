"""Mask, stage, and acknowledge Codex feedback batches."""

import hashlib
import json
import sys
import time
from pathlib import Path

from local_config import HOME, atomic_write, file_lock
from roles import connection_cache


def feedback_dir(url: str, secret: str) -> Path:
    return HOME / ".staging" / "codex" / connection_cache(url, secret).name


def prune_feedback(url: str, secret: str) -> None:
    staging = feedback_dir(url, secret)
    if not staging.is_dir():
        return
    cutoff = time.time() - 7 * 24 * 60 * 60
    with file_lock(staging / ".lock"):
        for path in staging.iterdir():
            if (path.suffix in {".json", ".draft"} and path.is_file()
                and not path.is_symlink() and path.stat().st_mtime < cutoff):
                path.unlink()


def mask_feedback(payload: dict, batch: str) -> dict:
    from mask_diff import mask_text

    def mask(value):
        if isinstance(value, str):
            return mask_text(value)
        if isinstance(value, dict):
            return {key: mask(item) for key, item in value.items()}
        if isinstance(value, list):
            return [mask(item) for item in value]
        return value

    cleaned = mask({key: payload[key] for key in (
        "role_code", "session_scenario", "expected_outcome", "candidates", "source_session_hash",
    ) if key in payload})
    # Preserve gateway routing identifiers while masking proposal text.
    cleaned["batch_id"] = batch
    cleaned["role_code"] = payload["role_code"]
    for staged, original in zip(cleaned["candidates"], payload["candidates"]):  # noqa: B905 - Python 3.9
        for field in ("id", "target_code", "target_file"):
            if field in original:
                staged[field] = original[field]
    return cleaned


def write_feedback_batch(path: Path, payload: dict) -> None:
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != payload:
            raise ValueError("该批次已暂存，请重用原内容")
        return
    atomic_write(path, json.dumps(payload, ensure_ascii=False))


def feedback(action: str, batch: str, url: str, secret: str) -> None:
    staging = feedback_dir(url, secret)
    private_staging = HOME / ".staging"
    private_staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    with file_lock(staging / ".lock"):
        if action in {"list", "list-drafts"}:
            pattern = "*.json" if action == "list" else "*.draft"
            batches = [json.loads(path.read_text(encoding="utf-8"))["batch_id"] for path in staging.glob(pattern)]
            print("\n".join(sorted(batches)))
            return
        if not 1 <= len(batch) <= 64 or any(not char.isprintable() for char in batch):
            raise ValueError("批次 ID 需为 1 至 64 个可打印字符")
        key = hashlib.sha256(batch.encode()).hexdigest()
        path = staging / f"{key}.json"
        draft_path = staging / f"{key}.draft"
        if action == "draft":
            payload = json.load(sys.stdin)
            payload["candidates"] = [
                {**item, "user_confirmed": False} for item in payload["candidates"]
                if item.get("category") != "skill_meta"
            ][:5]
            ids = [item["id"] for item in payload["candidates"]]
            if not ids or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
                raise ValueError("草稿需要 1 至 5 条带唯一编号的候选")
            write_feedback_batch(draft_path, mask_feedback(payload, batch))
            path = draft_path
        elif action == "confirm":
            selected = json.load(sys.stdin)
            payload = json.loads(draft_path.read_text(encoding="utf-8"))
            ids = {item["id"] for item in payload["candidates"]}
            if not isinstance(selected, list) or any(not isinstance(item, str) or item not in ids
                                                     for item in selected):
                raise ValueError("请提供草稿中用户明确选择的候选编号数组")
            chosen = set(selected)
            payload["candidates"] = [
                {**item, "user_confirmed": True} for item in payload["candidates"]
                if item["id"] in chosen and item.get("category") != "preference"
            ]
            if not payload["candidates"]:
                print("没有待提交候选，草稿已保留。")
                return
            write_feedback_batch(path, payload)
        elif action == "stage":
            if draft_path.exists():
                raise ValueError("手动草稿请通过 feedback confirm 确认候选")
            payload = json.load(sys.stdin)
            payload["candidates"] = [
                item for item in payload["candidates"]
                if item.get("user_confirmed") is True and item.get("category") not in {"preference", "skill_meta"}
            ][:5]
            if not payload["candidates"]:
                raise ValueError("没有可确认提交的候选")
            write_feedback_batch(path, mask_feedback(payload, batch))
        elif action == "ack":
            response = json.load(sys.stdin)
            if (type(response.get("feedback_id")) is not int or response["feedback_id"] < 1
                or not (response.get("accepted") or response.get("deduped"))):
                raise ValueError("尚未确认提交成功，保留暂存")
            if not path.is_file():
                raise ValueError("没有待提交批次，请先确认候选")
            path.unlink()
            draft_path.unlink(missing_ok=True)
            print(f"反馈已入池，feedback_id={response['feedback_id']}")
            return
        elif action == "read-draft":
            path = draft_path
        elif action != "read":
            raise ValueError("未知反馈操作")
        print(path.read_text(encoding="utf-8"))
