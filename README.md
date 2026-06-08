# hermes-plugin-context-compressor

Hermes Agent plugin — automatically compress large tool results to save context tokens.

## How It Works

When a tool returns a large JSON array (>1500 chars, >20 items), the plugin hooks into `transform_tool_result`, calls `compress_output.py` to keep only the most informative subset + anomalies/errors, and injects a **CCR (Content Compression with Retrieval)** marker so the original data can be restored on demand via `@retrieve <id>`.

Fail-open: any error or non-applicable result passes through unchanged — zero risk to the agent loop.

## Installation

```bash
hermes plugins install yunzhongying2003/hermes-plugin-context-compressor --enable
```

After install, restart the gateway:

```bash
hermes gateway restart
```

## Structure

```
~/.hermes/plugins/context-compressor/
├── plugin.yaml          Plugin manifest
├── __init__.py          Hook registration + compression logic
├── scripts/
│   ├── compress_output.py   Compression engine
│   └── ccr-retrieve.py      CCR data restoration tool
└── README.md
```

Scripts are auto-symlinked to `~/.hermes/scripts/` on plugin load for standalone use.

## Usage (standalone)

```bash
echo '{"results": [...]}' | python3 ~/.hermes/scripts/compress_output.py

# Restore compressed data
python3 ~/.hermes/scripts/ccr-retrieve.py <uuid>

# List CCR cache
python3 ~/.hermes/scripts/ccr-retrieve.py --list
```

## License

MIT
