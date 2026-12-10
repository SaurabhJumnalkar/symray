# SymRay MCP Server Guide

SymRay includes a lightweight, zero-dependency **Model Context Protocol (MCP)** JSON-RPC 2.0 server supporting protocol versions `2025-03-26` and `2024-11-05`.

It runs in two modes:
1. **Local `stdio` mode (`symray mcp .`)** — full read-only graph tools **plus `reindex_repo`** for your local or private repositories, with SQLite stored in SymRay's OS user-cache directory.
2. **Remote HTTP Demo (`https://symray.up.railway.app/mcp`)** — read-only Streamable HTTP demo restricted to the 3 prewarmed showcase repositories (`karpathy/nanoGPT`, `expressjs/express`, `auth0/java-jwt`).

---

## 1. Local `stdio` Setup (Recommended for Your Repos)

Install SymRay (`pip install symray` or `pipx install symray`), then register `symray mcp .` with your coding agent.

> **Windows Smart App Control note:** If Windows blocks `symray.exe`, use `"command": "python"` with `"args": ["-m", "symray", "mcp", "."]` (or point directly to `.venv\Scripts\python.exe`).

### Claude Code

```bash
claude mcp add --transport stdio symray -- symray mcp .
```

Or add `.mcp.json` at your repository root:

```json
{
  "mcpServers": {
    "symray": {
      "command": "symray",
      "args": ["mcp", "."]
    }
  }
}
```

### Cursor

Add `.cursor/mcp.json` (or global `~/.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "symray": {
      "command": "symray",
      "args": ["mcp", "."]
    }
  }
}
```

### Gemini CLI

Add to `~/.gemini/settings.json` or project-local `.gemini/settings.json`:

```json
{
  "mcpServers": {
    "symray": {
      "command": "symray",
      "args": ["mcp", "."]
    }
  }
}
```

### CLI Options (`symray mcp`)

- `symray mcp [path]` — repository directory to index and serve (defaults to `.`).
- `--reindex` — force a fresh parse before starting the stdio loop.
- `--db, -d <path>` — override the SQLite database path (defaults to OS user cache).

All diagnostic logging is forced to `stderr`; `stdout` strictly emits newline-delimited JSON-RPC 2.0 responses.

---

## 2. Remote HTTP Demo (`https://symray.up.railway.app/mcp`)

> **Demo Scope:** In public mode (`SYMRAY_PUBLIC_MODE=true`), `POST /mcp` is strictly a **read-only showcase demo** limited to `karpathy/nanoGPT`, `expressjs/express`, and `auth0/java-jwt`. It never clones or indexes arbitrary repos, omits/rejects `reindex_repo`, and rejects non-showcase `snapshot_id` values.

Visit [`GET https://symray.up.railway.app/mcp`](https://symray.up.railway.app/mcp) to inspect available showcase `snapshot_id` values, demo notice, and exposed tools.

### Claude Code (Remote HTTP Demo)

```bash
claude mcp add --transport http symray-demo https://symray.up.railway.app/mcp
```

Or in `.mcp.json`:

```json
{
  "mcpServers": {
    "symray-demo": {
      "type": "http",
      "url": "https://symray.up.railway.app/mcp"
    }
  }
}
```

### Cursor (Remote HTTP Demo)

In `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "symray-demo": {
      "type": "http",
      "url": "https://symray.up.railway.app/mcp"
    }
  }
}
```

### Gemini CLI (Remote HTTP Demo)

> **Note:** Gemini CLI uses `httpUrl` (not `url`) for Streamable HTTP MCP servers.

In `~/.gemini/settings.json` or `.gemini/settings.json`:

```json
{
  "mcpServers": {
    "symray-demo": {
      "httpUrl": "https://symray.up.railway.app/mcp"
    }
  }
}
```

### Direct HTTP Examples (`curl` & PowerShell)

**Discover showcase snapshots (`GET /mcp`):**

```bash
curl -sS https://symray.up.railway.app/mcp | jq .
```

**Run `repo_overview` (`POST /mcp`):**

```bash
curl -sS -X POST https://symray.up.railway.app/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"repo_overview","arguments":{}}}'
```

**Target a specific showcase snapshot (`?snapshot_id=...` or `arguments.snapshot_id`):**

```powershell
Invoke-RestMethod -Method Post `
  -Uri "https://symray.up.railway.app/mcp?snapshot_id=<SHOWCASE_SNAPSHOT_ID>" `
  -ContentType "application/json" `
  -Body '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search_symbols","arguments":{"query":"forward","limit":10}}}'
```

### Remote Controls & Limits

- **Kill-Switch (`SYMRAY_ENABLE_REMOTE_MCP`):** Set to `false` to disable `GET /mcp` and `POST /mcp` immediately (returns HTTP `503`).
- **Rate Limit (`SYMRAY_MCP_RATE_LIMIT_PER_MIN`):** Dedicated per-IP limit (default `20` requests/minute; returns HTTP `429` with `Retry-After`).
- **Payload Cap:** Requests larger than `64 KB` are rejected with HTTP `413`.
- **Snapshot Leases:** Every remote `tools/call` acquires a reference-counted `SnapshotCache` reader lease so concurrent cache evictions cannot interrupt active queries.

---

## 3. Tool Reference

| Tool | Arguments (Defaults & Caps) | Returns |
| --- | --- | --- |
| `repo_overview` | `{}` (no arguments) | Repo metadata, node/edge counts (`files`, `classes`, `functions`, `edges`), language breakdown, top 10 hub files, top 10 complexity hotspots |
| `search_symbols` | `query` (required), `kind?` (`file` \| `class` \| `function`), `limit` (default `20`, max `50`) | Ranked matching symbols with `id`, `name`, `kind`, `file_path`, `start_line`, `end_line` |
| `symbol_context` | `symbol` (required: exact ID or name) | Metadata, parent container, docstring, and 1-hop callers & callees (capped at `30` each); returns candidate IDs if ambiguous |
| `blast_radius` | `symbol` (required), `depth` (default `2`, max `4`), `limit` (default `50`, max `100`) | Upstream callers (with hop depths), downstream callees, and mapped `affected_tests` / `affected_test_files` |
| `trace_path` | `source` (required), `target` (required), `max_depth` (default `6`, max `10`) | Deterministic shortest directed call/import path with `hops`, `node_ids`, and line-level edge `steps` |
| `health_xray` | `limit` (default `15`, max `30`) | Summary metrics plus top circular imports, hub files, complexity hotspots, and orphan/dead-code candidates |
| `reindex_repo` | `{}` (**local `stdio` mode only**) | Re-parses the active local repository and returns updated `node_count`, `edge_count`, and `error_count` |

### Recommended Agent Workflow

1. Call `repo_overview` once to orient on languages, hubs, and hotspots.
2. Use `search_symbols` to find exact `node_id` values before editing or inspecting.
3. Call `symbol_context` on a symbol to see its immediate callers/callees and docstring.
4. Before refactoring a function or type, call `blast_radius` to identify every caller and affected test file to run.
5. After editing files locally, call `reindex_repo` so subsequent queries reflect your changes.
