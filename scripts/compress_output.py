#!/usr/bin/env python3
"""
compress_output.py — 轻量级上下文压缩工具

从 stdin 读取 JSON 格式的 tool output，分析内容并输出智能裁剪后的结果。
只保留信息量最大的子集，同时确保异常/错误条目 100% 保留。

完整版包含 CCR（Content Compression with Retrieval）支持：
在压缩前自动保存原始数据到 ~/.hermes/ccr/，LLM 可通过 @retrieve <id> 还原。

用法:
    echo '{"results": [...]}' | python3 compress_output.py
    cat big_output.json | python3 compress_output.py --max-items 20
    echo '{"data": [...]}' | python3 compress_output.py --no-ccr   # 不保存原始数据

还原:
    python3 ~/.hermes/scripts/ccr-retrieve.py <uuid>
    # 或简写: ccr <uuid>

纯 Python 标准库实现，无外部依赖。
"""

import json
import sys
import math
import re
import uuid
import os
import datetime

# ── 配置 ──────────────────────────────────────────────────
MAX_ITEMS = 20           # 最大保留条目数
KEEP_HEAD = 0.3          # 保留前 30%（展示 schema）
KEEP_TAIL = 0.15         # 保留后 15%（展示最新结果）
MIN_ITEMS_TO_ANALYZE = 5 # < 5 条不压缩
MIN_TOKENS_TO_CRUSH = 50 # < 50 token 不压缩
ERROR_KEYWORDS = ["error", "exception", "failed", "critical", "fatal", "panic", "timeout"]
CCR_DIR = os.path.expanduser("~/.hermes/ccr")
CCR_MAX_AGE_DAYS = 7     # 自动清理超过 7 天的缓存
# ──────────────────────────────────────────────────────────


def estimate_tokens(text):
    """粗略估计 token 数量（~4 chars/token）"""
    return len(text) // 4


def has_error_keyword(item_str):
    """检查条目是否包含错误关键词"""
    lower = item_str.lower()
    return any(kw in lower for kw in ERROR_KEYWORDS)


def short_id():
    """生成简短 ID（8 字符，方便 @retrieve）"""
    return uuid.uuid4().hex[:8]


def save_original(data, ccr_id=None):
    """压缩前保存原始数据到 CCR 目录"""
    if ccr_id is None:
        ccr_id = short_id()
    os.makedirs(CCR_DIR, exist_ok=True)
    path = os.path.join(CCR_DIR, f"{ccr_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"ccr_id": ccr_id, "saved_at": datetime.datetime.now().isoformat(),
                    "data": data}, f, ensure_ascii=False, indent=2)
    return ccr_id


def list_ccr_cache():
    """列出所有 CCR 缓存"""
    if not os.path.isdir(CCR_DIR):
        return []
    entries = []
    for fname in os.listdir(CCR_DIR):
        if fname.endswith(".json"):
            path = os.path.join(CCR_DIR, fname)
            stat = os.stat(path)
            ccr_id = fname[:-5]
            try:
                with open(path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                saved_at = meta.get("saved_at", "unknown")
            except (json.JSONDecodeError, FileNotFoundError):
                saved_at = "corrupted"
            entries.append({
                "id": ccr_id,
                "path": path,
                "size": stat.st_size,
                "saved_at": saved_at
            })
    return sorted(entries, key=lambda e: e["saved_at"], reverse=True)


def clean_old_ccr(max_age_days=CCR_MAX_AGE_DAYS):
    """清理超过 max_age_days 的 CCR 缓存"""
    if not os.path.isdir(CCR_DIR):
        return 0
    now = datetime.datetime.now()
    removed = 0
    for fname in os.listdir(CCR_DIR):
        if fname.endswith(".json"):
            path = os.path.join(CCR_DIR, fname)
            stat = os.stat(path)
            mtime = datetime.datetime.fromtimestamp(stat.st_mtime)
            if (now - mtime).days >= max_age_days:
                os.remove(path)
                removed += 1
    return removed


def extract_json_arrays(data):
    """从任意 JSON 中提取所有顶层数组"""
    arrays = []
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, list) and len(value) > 0:
                arrays.append((key, value))
            elif isinstance(value, dict):
                arrays.extend(extract_json_arrays(value))
    elif isinstance(data, list):
        arrays.append(("_root", data))
    return arrays


def compute_diversity_score(item, fields):
    """计算条目的信息多样性分数"""
    score = 0.0
    item_str = str(item)
    lower = item_str.lower()

    # 错误关键词加分
    for kw in ERROR_KEYWORDS:
        if kw in lower:
            score += 10.0

    # 字段值长度多样性
    if isinstance(item, dict):
        for f in fields[:5]:  # 只看前 5 个字段
            val = item.get(f)
            if val is not None:
                vlen = len(str(val))
                score += min(vlen / 50, 1.0)  # 最长文本给 1 分
    else:
        vlen = len(item_str)
        score += min(vlen / 100, 1.0)

    return score


def is_numeric(val):
    try:
        float(val)
        return True
    except (ValueError, TypeError):
        return False


def find_anomalies(items, field):
    """找出数值型字段的异常值（超过 2σ）"""
    values = []
    for item in items:
        if isinstance(item, dict) and field in item:
            v = item[field]
            if is_numeric(v):
                values.append((item, float(v)))

    if len(values) < 4:
        return set()

    nums = [v[1] for v in values]
    mean = sum(nums) / len(nums)
    variance = sum((x - mean) ** 2 for x in nums) / len(nums)
    std = math.sqrt(variance) if variance > 0 else 0

    if std == 0:
        return set()

    anomaly_indices = set()
    for i, (item, val) in enumerate(values):
        if abs(val - mean) > 2 * std:
            orig_idx = items.index(item)
            anomaly_indices.add(orig_idx)

    return anomaly_indices


def compress_json_array(items, array_key, max_items=MAX_ITEMS):
    """压缩一个 JSON 数组"""
    n = len(items)

    if n <= MIN_ITEMS_TO_ANALYZE or n <= max_items:
        return items, {"advised": False}

    meta = {"advised": True, "original_count": n}
    keep_indices = set()

    # 1. 错误条目 100% 保留（安全阀）
    for i, item in enumerate(items):
        if has_error_keyword(json.dumps(item)):
            keep_indices.add(i)

    # 2. 数值异常值（安全阀）
    if items and isinstance(items[0], dict):
        for field in items[0]:
            if is_numeric(items[0][field]):
                keep_indices.update(find_anomalies(items, field))
                break

    error_count = len(keep_indices)
    remaining_budget = max_items - error_count

    if remaining_budget <= 0:
        meta["result"] = "error_only"
        return [items[i] for i in sorted(keep_indices)[:max_items]], meta

    # 3. 前 KEEP_HEAD 比例
    head_count = min(max(int(n * KEEP_HEAD), 3), remaining_budget // 2)
    for i in range(min(head_count, n)):
        if i not in keep_indices and len(keep_indices) < max_items:
            keep_indices.add(i)

    # 4. 后 KEEP_TAIL 比例
    tail_count = min(max(int(n * KEEP_TAIL), 2), remaining_budget // 2)
    for i in range(max(0, n - tail_count), n):
        if i not in keep_indices and len(keep_indices) < max_items:
            keep_indices.add(i)

    # 5. 剩余预算：按多样性分数择优
    fields = list(items[0].keys()) if isinstance(items[0], dict) else []
    candidates = [
        (i, compute_diversity_score(items[i], fields))
        for i in range(n) if i not in keep_indices
    ]
    candidates.sort(key=lambda x: -x[1])

    for i, score in candidates:
        if len(keep_indices) >= max_items:
            break
        keep_indices.add(i)

    # 按原顺序输出
    result = [items[i] for i in sorted(keep_indices)]
    meta["compressed_count"] = len(result)
    return result, meta


def compress(data, max_items=MAX_ITEMS, ccr_id=None):
    """主压缩函数，支持 CCR"""

    # 处理不同类型
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            return data, None  # 不是 JSON，原样返回

    # 估算原始大小
    raw_json = json.dumps(data, ensure_ascii=False)
    tokens_before = estimate_tokens(raw_json)

    # 如果太小就不压缩，也不保存 CCR
    if tokens_before < MIN_TOKENS_TO_CRUSH:
        return data, None

    # 保存原始数据到 CCR（调用方传入 ccr_id 则用）
    ccr_id = save_original(data, ccr_id)

    # 当层级是 {"key": [...]} 这种结构时
    if isinstance(data, dict):
        result = {}
        total_original = 0
        total_compressed = 0
        compression_notes = []
        any_compressed = False

        for key, value in data.items():
            if isinstance(value, list) and len(value) > MIN_ITEMS_TO_ANALYZE:
                compressed_list, meta = compress_json_array(value, key, max_items)
                result[key] = compressed_list
                total_original += meta.get("original_count", len(value))
                total_compressed += len(compressed_list)
                if meta.get("advised") and len(compressed_list) < len(value):
                    any_compressed = True
                    compression_notes.append(
                        f"{key}: {len(value)}→{len(compressed_list)} 条 "
                        f"(压 {100 - len(compressed_list)*100//len(value)}%)"
                    )
            elif isinstance(value, dict):
                sub, _ = compress(value, max_items)
                result[key] = sub
            else:
                result[key] = value

        if compression_notes:
            result["_compression_note"] = (
                f"[压缩信息] 原始 {total_original} 条 → 保留 {total_compressed} 条 "
                f"({'/'.join(n for n in compression_notes)})"
            )

        if any_compressed:
            result["_ccr_note"] = (
                f"[CCR 可逆] 原始数据已保存，说 @retrieve {ccr_id} 可还原完整数据"
            )

        return result, ccr_id

    elif isinstance(data, list) and len(data) > MIN_ITEMS_TO_ANALYZE:
        compressed, meta = compress_json_array(data, "_root", max_items)
        result = compressed
        if meta.get("advised") and len(compressed) < len(data):
            if isinstance(result, list):
                result = compressed.copy()
                result.append({
                    "_compression_note": f"[压缩信息] 原始 {len(data)} 条 → 保留 {len(compressed)} 条",
                    "_ccr_note": f"[CCR 可逆] 原始数据已保存，说 @retrieve {ccr_id} 可还原完整数据"
                })
            return result, ccr_id

    return data, None


def main():
    import argparse

    parser = argparse.ArgumentParser(description="轻量级上下文压缩工具 (含 CCR 可逆压缩)")
    parser.add_argument("--max-items", type=int, default=MAX_ITEMS,
                        help=f"最大保留条目数（默认 {MAX_ITEMS}）")
    parser.add_argument("--stats", action="store_true",
                        help="只输出统计信息，不输出压缩结果")
    parser.add_argument("--no-ccr", action="store_true",
                        help="不保存原始数据到 CCR")
    parser.add_argument("--ccr-list", action="store_true",
                        help="列出当前所有 CCR 缓存")
    parser.add_argument("--ccr-clean", action="store_true",
                        help="清理超过 {CCR_MAX_AGE_DAYS} 天的 CCR 缓存")
    args = parser.parse_args()

    # CCR 管理命令
    if args.ccr_list:
        entries = list_ccr_cache()
        if not entries:
            print(json.dumps({"ccr_count": 0, "entries": []}, ensure_ascii=False, indent=2))
        else:
            print(json.dumps({"ccr_count": len(entries), "entries": entries},
                             ensure_ascii=False, indent=2))
        return

    if args.ccr_clean:
        removed = clean_old_ccr()
        print(json.dumps({"cleaned": removed}, ensure_ascii=False))
        return

    raw = sys.stdin.read()

    if not raw.strip():
        print(json.dumps({"error": "no input"}, ensure_ascii=False))
        sys.exit(1)

    tokens_before = estimate_tokens(raw)

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        # 不是 JSON，原样输出
        print(raw, end="")
        sys.exit(0)

    if args.no_ccr:
        result = compress(data, max_items=args.max_items)
        if isinstance(result, tuple):
            result = result[0]
        ccr_id = None
    else:
        result, ccr_id = compress(data, max_items=args.max_items)

    output = json.dumps(result, ensure_ascii=False, indent=2)
    tokens_after = estimate_tokens(output)

    if args.stats:
        stats = {
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "tokens_saved": tokens_before - tokens_after,
            "compression_ratio": round(1 - tokens_after / tokens_before, 3) if tokens_before > 0 else 0,
            "input_chars": len(raw),
            "output_chars": len(output),
        }
        if ccr_id:
            stats["ccr_id"] = ccr_id
            stats["ccr_hint"] = f"@retrieve {ccr_id}"
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    else:
        print(output)

    # 打印统计到 stderr
    if tokens_before > 0:
        ratio = 1 - tokens_after / tokens_before
        ccr_hint = f" | CCR: @retrieve {ccr_id}" if ccr_id else ""
        print(f"[compress] {tokens_before} → {tokens_after} tokens (-{ratio*100:.0f}%){ccr_hint}",
              file=sys.stderr)


if __name__ == "__main__":
    main()