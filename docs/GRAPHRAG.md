# SymRay Grounded GraphRAG Guide

SymRay's **Ask GraphRAG** feature answers codebase architecture questions by grounding the LLM strictly in a bounded *k*-hop dependency subgraph and verifying every cited symbol and `file:line` reference against the active graph snapshot.

> Static visualization, blast radius, PR impact, Health X-Ray, and PNG/SVG/Mermaid/Markdown exports remain **100% deterministic with $0 LLM cost**.

---

## 1. Grounded Retrieval & Citation Verification Pipeline

1. **Snapshot Pinning & Lease Safety ([`app.py`](../src/symray/api/app.py)):** `POST /api/ask` resolves the caller's `snapshot_id`, acquires a `SnapshotCache` reader lease, builds the retrieval context + verification snapshot, and closes SQLite **before** making any outbound LLM HTTP request.
2. **Seed Selection ([`retriever.py`](../src/symray/rag/retriever.py)):**
   - Tokenizes the question (stripping stop words), scores matching nodes, and picks up to `MAX_SEEDS = 4` seeds (prioritizing `focus_node_id` if active in the UI).
   - Falls back to architectural hubs or entrypoints when no lexical match exists.
3. **Bounded *k*-Hop Subgraph Extraction ([`subgraph.py`](../src/symray/core/subgraph.py)):**
   - Expands `max_hops` (`default=2`, range `0..5`) up to `max_nodes` (`default=30`, range `1..100`), prioritizing `CALLS` and `IMPORTS` edges before `CONTAINS` siblings.
   - Assembles a budget-capped (`12,000` chars) prompt containing `SYMBOLS`, `DEPENDENCY EDGES (WITH LINE PROOFS)`, `HEALTH X-RAY SUMMARY` (when architectural/health terms appear), and `LOCAL SOURCE EXCERPTS` (only in local mode when `SYMRAY_PUBLIC_MODE=false`).
4. **Deterministic Citation Verification ([`citations.py`](../src/symray/rag/citations.py)):**
   - Parses `[<symbol_id>]`, unbracketed `file::symbol` IDs, and `file_path:line` citations across Python, JS/TS, Java, Go, and Rust.
   - Verifies each citation against `GraphVerificationSnapshot` (`nodes_by_id`, symbol line ranges, edge proof lines, and file bounds) and marks each pill verified or unverified in the UI. Verified chips pan and select the cited symbol on the canvas.

---

## 2. BYOK Providers, Local Ollama & SSRF Protections

### Public Mode (Browser BYOK)

In public mode (`SYMRAY_PUBLIC_MODE=true`), SymRay never stores or logs API keys on the server (`ByokCredentials.api_key` uses `repr=False`). Non-secret endpoint preferences (`base_url`, `model`) are saved in browser `localStorage` (`symray_byok`), while your `api_key` is kept strictly in browser `sessionStorage` (`symray_byok_key`, cleared automatically when the tab closes) and transmitted per-request over HTTPS to `/api/ask` to call your selected provider.

For SSRF protection, [`validate_byok_base_url()`](../src/symray/rag/llm.py) enforces:
- `https://` on standard port `443` only, with no embedded credentials or query/fragment strings.
- Redirects disabled (`follow_redirects=False`).
- Private, loopback, link-local, and cloud-metadata IPs/hostnames blocked (`127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.169.254`, `::1`, `.localhost`, `.local`, `.internal`).
- Strict public host allowlist (`PUBLIC_BYOK_ALLOWED_HOSTS`):

| Provider | Base URL | Example Model |
| --- | --- | --- |
| **Google Gemini (OpenAI compat)** | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| **Groq** | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| **OpenRouter** | `https://openrouter.ai/api/v1` | `anthropic/claude-sonnet-4` |
| **OpenAI** | `https://api.openai.com/v1` | `gpt-4o-mini` |
| **NVIDIA NIM** | `https://integrate.api.nvidia.com/v1` | `meta/llama-3.1-70b-instruct` |

### Local Mode (Ollama or Any OpenAI-Compatible Endpoint)

When running locally (`symray serve .`), you can use Ollama with zero external API calls:

```bash
ollama pull llama3.1
symray serve /path/to/your/repo
```

Or configure an OpenAI-compatible server via environment variables:

```bash
export SYMRAY_LLM_PROVIDER=openai
export SYMRAY_LLM_BASE_URL=https://api.groq.com/openai/v1
export SYMRAY_LLM_API_KEY=gsk_...
export SYMRAY_LLM_MODEL=llama-3.3-70b-versatile
symray serve /path/to/your/repo
```

---

## 3. Example Questions for Showcase Repositories

Try these prompts on the live demo ([symray.up.railway.app](https://symray.up.railway.app)) after selecting a showcase repository:

- **`karpathy/nanoGPT` (Python):**
  - *"Trace how `GPT.forward` connects to attention blocks and configuration parameters."*
  - *"Which files are the highest fan-in hubs and what breaks if `model.py` changes?"*
- **`expressjs/express` (JavaScript):**
  - *"How does `app.handle` route requests through the router and middleware layers?"*
  - *"Which modules have circular imports or the highest complexity?"*
- **`auth0/java-jwt` (Java):**
  - *"How do `JWT.require` and `JWTVerifier.verify` interact across packages?"*
  - *"What tests are affected if `Algorithm` or token verification changes?"*
