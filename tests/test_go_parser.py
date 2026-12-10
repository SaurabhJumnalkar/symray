"""Offline unit tests for GoParser."""

from __future__ import annotations

from pathlib import Path

from symray.core.analyzer import GraphAnalyzer
from symray.core.go_parser import GoParser
from symray.core.models import EdgeKind, NodeKind, RepoMeta
from symray.core.parser_base import MAX_SNIPPET_LEN
from symray.core.store import GraphStore


def _build_go_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "go.mod").write_text("module example.com/acme\n\ngo 1.22\n", encoding="utf-8")
    (root / "internal" / "store").mkdir(parents=True)
    (root / "pkg" / "server").mkdir(parents=True)
    (root / "cmd" / "app").mkdir(parents=True)

    (root / "internal" / "store" / "repo.go").write_text(
        "package store\n"
        "\n"
        "// Repo persists records.\n"
        "type Repo struct {\n"
        "    DSN string\n"
        "}\n"
        "\n"
        "// NewRepo constructs a Repo.\n"
        "func NewRepo(dsn string) *Repo {\n"
        "    return &Repo{DSN: dsn}\n"
        "}\n"
        "\n"
        "// Save validates and writes a key.\n"
        "func (r *Repo) Save(key string) error {\n"
        "    if key == \"\" || len(key) > 64 {\n"
        "        for i := 0; i < 2; i++ {\n"
        "            switch i {\n"
        "            case 0:\n"
        "                return nil\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "    return nil\n"
        "}\n",
        encoding="utf-8",
    )

    (root / "pkg" / "server" / "server.go").write_text(
        "package server\n"
        "\n"
        "import (\n"
        "    \"fmt\"\n"
        "    st \"example.com/acme/internal/store\"\n"
        ")\n"
        "\n"
        "// Handler processes incoming requests.\n"
        "type Handler interface {\n"
        "    Handle(id string) error\n"
        "}\n"
        "\n"
        "// Server serves HTTP traffic.\n"
        "type Server struct {\n"
        "    repo *st.Repo\n"
        "}\n"
        "\n"
        "func NewServer(r *st.Repo) *Server {\n"
        "    return &Server{repo: r}\n"
        "}\n"
        "\n"
        "func (s *Server) Handle(id string) error {\n"
        "    _ = fmt.Sprintf(\"%s\", id)\n"
        "    return s.repo.Save(id)\n"
        "}\n"
        "\n"
        "func (s Server) Ping() string {\n"
        "    return \"pong\"\n"
        "}\n",
        encoding="utf-8",
    )

    (root / "pkg" / "server" / "server_test.go").write_text(
        "package server\n"
        "\n"
        "import (\n"
        "    \"testing\"\n"
        "    \"example.com/acme/internal/store\"\n"
        ")\n"
        "\n"
        "func TestServerHandle(t *testing.T) {\n"
        "    repo := store.NewRepo(\"mem\")\n"
        "    srv := NewServer(repo)\n"
        "    _ = srv.Handle(\"ok\")\n"
        "    _ = srv.Ping()\n"
        "}\n"
        "\n"
        "func BenchmarkPing(b *testing.B) {\n"
        "    srv := Server{}\n"
        "    _ = srv.Ping()\n"
        "}\n"
        "\n"
        "func ExamplePing() {\n"
        "    srv := Server{}\n"
        "    _ = srv.Ping()\n"
        "}\n",
        encoding="utf-8",
    )

    (root / "cmd" / "app" / "main.go").write_text(
        "package main\n"
        "\n"
        "import (\n"
        "    \"example.com/acme/internal/store\"\n"
        "    \"example.com/acme/pkg/server\"\n"
        ")\n"
        "\n"
        "func main() {\n"
        "    r := store.NewRepo(\"sqlite\")\n"
        "    s := server.NewServer(r)\n"
        "    _ = s.Handle(\"boot\")\n"
        "}\n",
        encoding="utf-8",
    )
    return root


def test_go_parser_structs_interfaces_receivers_imports_and_tests(tmp_path: Path) -> None:
    go_repo = _build_go_repo(tmp_path / "go_repo")
    parser = GoParser()
    result = parser.parse_directory(go_repo)

    assert result.errors == []
    nodes_by_id = {n.id: n for n in result.nodes}
    assert len(nodes_by_id) == len(result.nodes)

    for node in result.nodes:
        assert node.language == "go"
        assert "\\" not in node.id

    repo_struct = nodes_by_id["internal/store/repo.go::Repo"]
    assert repo_struct.kind == NodeKind.CLASS
    assert "Repo persists records." in repo_struct.docstring

    handler_iface = nodes_by_id["pkg/server/server.go::Handler"]
    assert handler_iface.kind == NodeKind.CLASS
    assert "Handler processes incoming requests." in handler_iface.docstring
    assert "pkg/server/server.go::Handler.Handle" in nodes_by_id

    # Pointer and value receivers parented to Server
    handle_fn = nodes_by_id["pkg/server/server.go::Server.Handle"]
    ping_fn = nodes_by_id["pkg/server/server.go::Server.Ping"]
    assert handle_fn.kind == NodeKind.FUNCTION
    assert ping_fn.kind == NodeKind.FUNCTION

    contains_pairs = {
        (e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.CONTAINS
    }
    assert ("pkg/server/server.go::Server", "pkg/server/server.go::Server.Handle") in contains_pairs
    assert ("pkg/server/server.go::Server", "pkg/server/server.go::Server.Ping") in contains_pairs

    # Complexity: base 1 + if + || + for + case = 5
    save_fn = nodes_by_id["internal/store/repo.go::Repo.Save"]
    assert save_fn.complexity >= 5

    # Entrypoint and Go test flags
    assert nodes_by_id["cmd/app/main.go::main"].is_entrypoint is True
    assert nodes_by_id["pkg/server/server_test.go"].is_test is True
    assert nodes_by_id["pkg/server/server_test.go::TestServerHandle"].is_test is True
    assert nodes_by_id["pkg/server/server_test.go::BenchmarkPing"].is_test is True
    assert nodes_by_id["pkg/server/server_test.go::ExamplePing"].is_test is True

    # Grouped import resolved via go.mod
    import_pairs = {(e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.IMPORTS}
    assert ("pkg/server/server.go", "internal/store/repo.go") in import_pairs
    assert ("cmd/app/main.go", "pkg/server/server.go") in import_pairs

    # Cross-file selector and receiver calls
    call_pairs = {(e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.CALLS}
    assert (
        "pkg/server/server.go::Server.Handle",
        "internal/store/repo.go::Repo.Save",
    ) in call_pairs
    assert ("cmd/app/main.go::main", "pkg/server/server.go::Server.Handle") in call_pairs
    assert (
        "pkg/server/server_test.go::TestServerHandle",
        "pkg/server/server.go::Server.Handle",
    ) in call_pairs

    for edge in result.edges:
        assert edge.source_line >= 1
        assert len(edge.snippet) <= MAX_SNIPPET_LEN

    # SQLite + GraphAnalyzer blast radius reports affected Go tests
    db_path = tmp_path / "go.db"
    with GraphStore(db_path) as store:
        store.save_graph(RepoMeta(repo_name="acme/go-app"), result)
        impact = GraphAnalyzer(store).get_impact("internal/store/repo.go::Repo.Save", max_depth=5)

    affected_ids = {n.id for n in impact.affected_nodes}
    test_ids = {n.id for n in impact.affected_tests}
    assert "pkg/server/server.go::Server.Handle" in affected_ids
    assert "cmd/app/main.go::main" in affected_ids
    assert "pkg/server/server_test.go::TestServerHandle" in test_ids


def test_go_parser_syntax_error_still_returns_parse_error(tmp_path: Path) -> None:
    bad = tmp_path / "broken.go"
    bad.write_text("package main\nfunc Broken( {\n", encoding="utf-8")
    res = GoParser().parse_directory(tmp_path)
    assert len(res.errors) == 1
    assert res.errors[0].file_path == "broken.go"
