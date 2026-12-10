"""Offline unit tests for RustParser."""

from __future__ import annotations

from pathlib import Path

from symray.core.analyzer import GraphAnalyzer
from symray.core.models import EdgeKind, NodeKind, RepoMeta
from symray.core.parser_base import MAX_SNIPPET_LEN
from symray.core.rust_parser import RustParser
from symray.core.store import GraphStore


def _build_rust_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Cargo.toml").write_text("[package]\nname = \"acme_rust\"\n", encoding="utf-8")
    (root / "src" / "store").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)

    (root / "src" / "store" / "mod.rs").write_text(
        "pub mod engine;\n",
        encoding="utf-8",
    )

    (root / "src" / "store" / "engine.rs").write_text(
        "/// Execution contract.\n"
        "pub trait Runner {\n"
        "    fn run(&self, val: i32) -> Result<i32, ()>;\n"
        "}\n"
        "\n"
        "/// Engine state.\n"
        "pub enum Status {\n"
        "    Ready,\n"
        "    Busy,\n"
        "}\n"
        "\n"
        "/// Core engine.\n"
        "pub struct Engine {\n"
        "    pub limit: i32,\n"
        "}\n"
        "\n"
        "impl Engine {\n"
        "    pub fn new(limit: i32) -> Self {\n"
        "        Self { limit }\n"
        "    }\n"
        "\n"
        "    fn check(&self, val: i32) -> Result<i32, ()> {\n"
        "        Ok(val)\n"
        "    }\n"
        "}\n"
        "\n"
        "impl Runner for Engine {\n"
        "    fn run(&self, val: i32) -> Result<i32, ()> {\n"
        "        let v = self.check(val)?;\n"
        "        if v > 0 && v < self.limit {\n"
        "            for _ in 0..2 {\n"
        "                match v {\n"
        "                    1 => return Ok(1),\n"
        "                    _ => {}\n"
        "                }\n"
        "            }\n"
        "        }\n"
        "        Ok(v)\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    (root / "src" / "lib.rs").write_text(
        "pub mod store;\n"
        "use crate::store::engine::{Engine, Runner};\n"
        "\n"
        "pub fn execute_job(val: i32) -> Result<i32, ()> {\n"
        "    let eng = Engine::new(10);\n"
        "    eng.run(val)\n"
        "}\n"
        "\n"
        "#[cfg(test)]\n"
        "mod unit_tests {\n"
        "    use super::*;\n"
        "\n"
        "    #[test]\n"
        "    fn test_execute_job() {\n"
        "        let _ = execute_job(1);\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    (root / "src" / "main.rs").write_text(
        "use crate::execute_job;\n"
        "\n"
        "fn main() {\n"
        "    let _ = execute_job(3);\n"
        "}\n",
        encoding="utf-8",
    )

    (root / "tests" / "integration_test.rs").write_text(
        "use acme_rust::store::engine::{Engine, Runner};\n"
        "\n"
        "#[tokio::test]\n"
        "async fn integration_runs_engine() {\n"
        "    let e = Engine::new(5);\n"
        "    let _ = e.run(2);\n"
        "}\n",
        encoding="utf-8",
    )
    return root


def test_rust_parser_structs_traits_impls_mods_calls_and_tests(tmp_path: Path) -> None:
    rs_repo = _build_rust_repo(tmp_path / "rs_repo")
    parser = RustParser()
    result = parser.parse_directory(rs_repo)

    assert result.errors == []
    nodes_by_id = {n.id: n for n in result.nodes}
    assert len(nodes_by_id) == len(result.nodes)

    for node in result.nodes:
        assert node.language == "rust"
        assert "\\" not in node.id

    engine_struct = nodes_by_id["src/store/engine.rs::Engine"]
    status_enum = nodes_by_id["src/store/engine.rs::Status"]
    runner_trait = nodes_by_id["src/store/engine.rs::Runner"]
    assert engine_struct.kind == NodeKind.CLASS
    assert status_enum.kind == NodeKind.CLASS
    assert runner_trait.kind == NodeKind.CLASS
    assert "Core engine." in engine_struct.docstring
    assert "Execution contract." in runner_trait.docstring

    # Methods parented to Engine struct
    contains_pairs = {
        (e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.CONTAINS
    }
    assert ("src/store/engine.rs::Engine", "src/store/engine.rs::Engine.new") in contains_pairs
    assert ("src/store/engine.rs::Engine", "src/store/engine.rs::Engine.run") in contains_pairs

    # Complexity: base 1 + ? + if + && + for + non-wildcard match arm = 6
    run_fn = nodes_by_id["src/store/engine.rs::Engine.run"]
    assert run_fn.complexity >= 6

    # Entrypoint and test recognition (#[cfg(test)], #[test], #[tokio::test], tests/*.rs)
    assert nodes_by_id["src/main.rs::main"].is_entrypoint is True
    assert nodes_by_id["src/lib.rs::unit_tests::test_execute_job"].is_test is True
    assert nodes_by_id["tests/integration_test.rs"].is_test is True
    assert nodes_by_id["tests/integration_test.rs::integration_runs_engine"].is_test is True

    # mod and use imports
    import_pairs = {(e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.IMPORTS}
    assert ("src/lib.rs", "src/store/mod.rs") in import_pairs
    assert ("src/store/mod.rs", "src/store/engine.rs") in import_pairs
    assert ("src/lib.rs", "src/store/engine.rs::Engine") in import_pairs
    assert ("src/main.rs", "src/lib.rs::execute_job") in import_pairs
    assert ("tests/integration_test.rs", "src/store/engine.rs::Engine") in import_pairs

    # Trait impl edge + scoped/method calls
    call_pairs = {(e.source_id, e.target_id) for e in result.edges if e.kind == EdgeKind.CALLS}
    assert ("src/store/engine.rs::Engine", "src/store/engine.rs::Runner") in call_pairs
    assert ("src/store/engine.rs::Engine.run", "src/store/engine.rs::Engine.check") in call_pairs
    assert ("src/lib.rs::execute_job", "src/store/engine.rs::Engine.new") in call_pairs
    assert ("src/lib.rs::execute_job", "src/store/engine.rs::Engine.run") in call_pairs
    assert ("src/main.rs::main", "src/lib.rs::execute_job") in call_pairs
    assert (
        "tests/integration_test.rs::integration_runs_engine",
        "src/store/engine.rs::Engine.run",
    ) in call_pairs

    for edge in result.edges:
        assert edge.source_line >= 1
        assert len(edge.snippet) <= MAX_SNIPPET_LEN

    # Blast radius finds both unit and integration tests
    db_path = tmp_path / "rust.db"
    with GraphStore(db_path) as store:
        store.save_graph(RepoMeta(repo_name="acme/rust-app"), result)
        impact = GraphAnalyzer(store).get_impact("src/store/engine.rs::Engine.run", max_depth=5)

    test_ids = {n.id for n in impact.affected_tests}
    assert "src/lib.rs::unit_tests::test_execute_job" in test_ids
    assert "tests/integration_test.rs::integration_runs_engine" in test_ids


def test_rust_parser_syntax_error_still_returns_parse_error(tmp_path: Path) -> None:
    bad = tmp_path / "broken.rs"
    bad.write_text("fn broken( {\n", encoding="utf-8")
    res = RustParser().parse_directory(tmp_path)
    assert len(res.errors) == 1
    assert res.errors[0].file_path == "broken.rs"
