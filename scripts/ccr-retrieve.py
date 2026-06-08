#!/usr/bin/env python3
"""
ccr-retrieve.py — CCR 数据还原工具

通过 @retrieve <uuid> 标识符，从 ~/.hermes/ccr/ 还原被压缩的原始数据。

用法:
    python3 ~/.hermes/scripts/ccr-retrieve.py <uuid>          # 还原指定缓存
    python3 ~/.hermes/scripts/ccr-retrieve.py <uuid> --stats  # 只查看统计信息
    python3 ~/.hermes/scripts/ccr-retrieve.py --list          # 列出所有缓存
    python3 ~/.hermes/scripts/ccr-retrieve.py --clean         # 清理超 7 天缓存

简写（别名已配到 .bashrc）:
    ccr <uuid>
    ccr --list
"""

import json
import sys
import os
import datetime

CCR_DIR = os.path.expanduser("~/.hermes/ccr")
CCR_MAX_AGE_DAYS = 7


def list_cache():
    """列出所有 CCR 缓存"""
    if not os.path.isdir(CCR_DIR):
        return []
    entries = []
    for fname in sorted(os.listdir(CCR_DIR)):
        if not fname.endswith(".json"):
            continue
        path = os.path.join(CCR_DIR, fname)
        stat = os.stat(path)
        ccr_id = fname[:-5]
        saved_at = "unknown"
        tokens = 0
        try:
            with open(path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            saved_at = meta.get("saved_at", "unknown")
            raw = json.dumps(meta.get("data", ""), ensure_ascii=False)
            tokens = len(raw) // 4
        except (json.JSONDecodeError, FileNotFoundError, OSError):
            saved_at = "corrupted"
        entries.append({
            "id": ccr_id,
            "saved_at": saved_at,
            "size": stat.st_size,
            "tokens": tokens,
        })
    return sorted(entries, key=lambda e: e["saved_at"], reverse=True)


def retrieve(ccr_id):
    """还原指定 ID 的原始数据"""
    path = os.path.join(CCR_DIR, f"{ccr_id}.json")
    if not os.path.isfile(path):
        print(json.dumps({"error": f"CCR 缓存 {ccr_id} 不存在"}, ensure_ascii=False))
        sys.exit(1)
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data


def clean_old():
    """清理过期缓存"""
    if not os.path.isdir(CCR_DIR):
        return 0
    now = datetime.datetime.now()
    removed = 0
    for fname in os.listdir(CCR_DIR):
        if not fname.endswith(".json"):
            continue
        path = os.path.join(CCR_DIR, fname)
        mtime = datetime.datetime.fromtimestamp(os.stat(path).st_mtime)
        if (now - mtime).days >= CCR_MAX_AGE_DAYS:
            os.remove(path)
            removed += 1
    return removed


def main():
    if len(sys.argv) < 2:
        print("用法:", file=sys.stderr)
        print(f"  {sys.argv[0]} <uuid>          还原数据", file=sys.stderr)
        print(f"  {sys.argv[0]} <uuid> --stats  查看统计", file=sys.stderr)
        print(f"  {sys.argv[0]} --list          列出缓存", file=sys.stderr)
        print(f"  {sys.argv[0]} --clean         清理过期", file=sys.stderr)
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "--list":
        entries = list_cache()
        print(json.dumps({"count": len(entries), "entries": entries},
                         ensure_ascii=False, indent=2))
        return

    if cmd == "--clean":
        removed = clean_old()
        print(json.dumps({"cleaned": removed, "max_age_days": CCR_MAX_AGE_DAYS},
                         ensure_ascii=False, indent=2))
        return

    # 还原指定 ID
    ccr_id = cmd
    data = retrieve(ccr_id)
    original = data.get("data")
    saved_at = data.get("saved_at", "unknown")

    if "--stats" in sys.argv:
        raw = json.dumps(original, ensure_ascii=False)
        print(json.dumps({
            "ccr_id": ccr_id,
            "saved_at": saved_at,
            "char_count": len(raw),
            "token_estimate": len(raw) // 4,
        }, ensure_ascii=False, indent=2))
    else:
        # 输出原始数据
        print(json.dumps(original, ensure_ascii=False, indent=2))
        print(f"[ccr-retrieve] 还原 {ccr_id}（保存于 {saved_at}）",
              file=sys.stderr)


if __name__ == "__main__":
    main()