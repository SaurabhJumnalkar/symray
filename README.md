# SymRay

**SymRay** turns any Python, JavaScript/TypeScript, or Java repository into a fast, proof-backed interactive dependency graph with zero LLM cost for static analysis.

## Key Features

- **Deterministic Multi-Language Parsing:** Python (`ast`) plus JavaScript/TypeScript and Java (`tree-sitter`) behind a unified SQLite + NetworkX graph engine.
- **Line-Level Source Proofs:** Click any dependency edge to inspect the exact `file:line` source snippet and surrounding context.
- **Upstream Blast Radius & Affected Tests:** Instantly compute transitive callers, importers, and impacted test suites for any symbol or GitHub Pull Request.
- **Shortest Path Tracer (`A -> B`) & Health X-Ray:** Trace call/import chains and detect circular imports, hub files, high cyclomatic complexity, and dead-code candidates.
- **Local-First CLI & Optional GraphRAG:** Zero-infrastructure Python + SQLite + NetworkX execution (`uvx symray serve .`), with optional local/BYOK GraphRAG Q&A.

## Quickstart

```bash
# Run directly with uvx (or pip install symray)
uvx symray serve /path/to/your/repo

# Or index and run Health X-Ray from the CLI
symray index /path/to/your/repo
symray analyze
```

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `SYMRAY_PUBLIC_MODE` | `false` | Enable public GitHub-only mode (disables local path indexing) |
| `SYMRAY_DB_PATH` | OS user cache | Override default SQLite database path |
| `SYMRAY_CACHE_DIR` | OS user cache | Override GitHub snapshot cache directory |
| `SYMRAY_GITHUB_TOKEN` | `""` | Optional GitHub token for higher API rate limits |
| `SYMRAY_MAX_FILES` | `1500` | Maximum source files parsed per repository |
| `SYMRAY_SHOWCASE_REPOS` | `karpathy/nanoGPT,expressjs/express,auth0/java-jwt` | Showcase repositories for public mode |
