"""
context-compressor plugin — 自动压缩大型 tool output

通过 `transform_tool_result` hook 自动拦截大型 JSON tool 输出，
调用 `compress_output.py` 压缩 + CCR 保存。
Fail-open: 任何异常都不会影响原有流程，原数据透传。
"""

import json
import os
import subprocess
import sys
import logging

logger = logging.getLogger(__name__)

# 插件自身目录（用于定位脚本文件）
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPT_DIR = os.path.join(PLUGIN_DIR, "scripts")

# 压缩阈值：超过这个字符数触发
MIN_CHARS_TO_COMPRESS = 1500
# 明确不压缩的 tool
SKIP_TOOLS = frozenset({
    # 视觉/多媒体类结果通常不需要压缩
    "vision_analyze",
    "browser_vision",
    "browser_snapshot",
    "browser_get_images",
    # 文本/语音类
    "text_to_speech",
    # 这些通常已经是最终输出
    "send_message",
    "clarify",
})
# 已压缩标记：如果结果已有这个字段，跳过
COMPRESSION_MARKER = "_compression_note"
CCR_MARKER = "_ccr_note"


def _resolve_script(name: str) -> str | None:
    """先找插件自带 scripts/，再找 ~/.hermes/scripts/"""
    local = os.path.join(SCRIPT_DIR, name)
    if os.path.isfile(local):
        return local
    fallback = os.path.expanduser(f"~/.hermes/scripts/{name}")
    if os.path.isfile(fallback):
        return fallback
    return None


def _ensure_symlink(src: str, dst: str) -> bool:
    """确保 dst 指向 src 的符号链接，如果 dst 不存在"""
    if os.path.islink(dst):
        if os.readlink(dst) == src:
            return False  # 已存在且正确
        os.unlink(dst)
    elif os.path.isfile(dst):
        return False  # 已有普通文件，不覆盖
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(src, dst)
        logger.info("context-compressor: symlinked %s → %s", src, dst)
        return True
    except OSError:
        logger.debug("context-compressor: symlink %s failed", dst)
        return False


def _should_compress(tool_name: str, result_str: str) -> bool:
    """判断这个 tool result 是否需要压缩"""
    # 跳过指定 tools
    if tool_name in SKIP_TOOLS:
        return False

    # 必须是字符串
    if not isinstance(result_str, str):
        return False

    # 长度必须超过阈值
    if len(result_str) < MIN_CHARS_TO_COMPRESS:
        return False

    # 必须是合法 JSON
    try:
        data = json.loads(result_str)
    except (json.JSONDecodeError, ValueError):
        return False

    # 必须包含大数组
    if isinstance(data, list):
        return len(data) > 20
    if isinstance(data, dict):
        for key, val in data.items():
            if isinstance(val, list) and len(val) > 20:
                return True
        # 也检查嵌套
        for key, val in data.items():
            if isinstance(val, dict):
                for k2, v2 in val.items():
                    if isinstance(v2, list) and len(v2) > 20:
                        return True

    return False


def _has_already_compressed(result_str: str) -> bool:
    """检查结果是否已经被压缩过（避免重复压缩）"""
    try:
        return COMPRESSION_MARKER in result_str and CCR_MARKER in result_str
    except Exception:
        return False


def _compress_result(result_str: str) -> str | None:
    """调用 compress_output.py 压缩结果，返回压缩后字符串"""
    script = _resolve_script("compress_output.py")
    if not script:
        logger.warning("context-compressor: compress_output.py not found")
        return None

    try:
        proc = subprocess.run(
            [sys.executable, script],
            input=result_str,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        logger.warning("context-compressor: compression timed out (30s)")
        return None
    except FileNotFoundError:
        logger.warning("context-compressor: compress_output.py not found")
        return None
    except Exception as e:
        logger.debug("context-compressor: subprocess error: %s", e)
        return None

    if proc.returncode != 0:
        # 非 JSON 输入 etc. — 原样透传
        if proc.stderr:
            logger.debug("context-compressor: stderr: %s", proc.stderr.strip())
        return None

    compressed = proc.stdout.strip()
    if not compressed:
        return None

    # 确认压缩后有变化
    if len(compressed) >= len(result_str) * 0.95:
        # 压缩率不到 5%，不值得换
        return None

    return compressed


def on_transform_tool_result(tool_name: str, args: dict, result: str,
                              task_id: str = "", session_id: str = "",
                              tool_call_id: str = "", duration_ms: float = 0.0,
                              **kwargs) -> str | None:
    """
    transform_tool_result hook handler.

    返回 str → 替换原结果
    返回 None → 原结果透传
    """
    # 不压缩
    if not _should_compress(tool_name, result):
        return None

    # 已经被压缩过
    if _has_already_compressed(result):
        return None

    logger.info(
        "context-compressor: compressing %s output (%d chars, tool=%s)",
        tool_name, len(result), tool_name,
    )

    compressed = _compress_result(result)
    if compressed is None:
        return None

    # 成功压缩，记录压缩统计
    before = len(result)
    after = len(compressed)
    saved = before - after
    ratio = (1 - after / before) * 100
    logger.info(
        "context-compressor: %s %d→%d chars (-%d, %.0f%%)",
        tool_name, before, after, saved, ratio,
    )

    return compressed


def register(ctx) -> None:
    """Plugin entry point: register the transform_tool_result hook."""
    # 将 scripts/ 下的工具脚本软链接到 ~/.hermes/scripts/
    for script_name in ("compress_output.py", "ccr-retrieve.py"):
        src = os.path.join(SCRIPT_DIR, script_name)
        if not os.path.isfile(src):
            continue
        dst = os.path.expanduser(f"~/.hermes/scripts/{script_name}")
        _ensure_symlink(src, dst)

    ctx.register_hook("transform_tool_result", on_transform_tool_result)