"""Offline unit tests for JavaParser."""

from __future__ import annotations

from pathlib import Path

from repograph.core.java_parser import JavaParser
from repograph.core.models import EdgeKind, NodeKind, RepoMeta
from repograph.core.parser_base import MAX_SNIPPET_LEN
from repograph.core.store import GraphStore

JAVA_REPO = Path(__file__).parent / "fixtures" / "java_repo"


def test_java_parser_nodes_overloads_and_erased_signatures() -> None:
    parser = JavaParser()
    result = parser.parse_directory(JAVA_REPO)

    assert result.errors == []
    nodes_by_id = {n.id: n for n in result.nodes}
    assert len(nodes_by_id) == len(result.nodes)

    for node in result.nodes:
        assert node.language == "java"
        assert "\\" not in node.id
        assert "\\" not in node.file_path

    user_svc = "src/main/java/com/acme/service/UserService.java"
    user_ctrl = "src/main/java/com/acme/web/UserController.java"
    app_main = "src/main/java/com/acme/AppMain.java"
    user_model = "src/main/java/com/acme/model/User.java"
    test_file = "src/test/java/com/acme/UserServiceTest.java"

    expected_ids = {
        user_model,
        f"{user_model}::User",
        user_svc,
        f"{user_svc}::UserService",
        f"{user_svc}::UserService.UserService()",
        f"{user_svc}::UserService.UserService(String)",
        f"{user_svc}::UserService.find(String)",
        f"{user_svc}::UserService.find(String,boolean)",
        f"{user_svc}::UserService.batch(Map,String[])",
        f"{user_svc}::UserService.batch(String)",
        f"{user_svc}::UserService.scoreUser",
        f"{user_svc}::UserService.deadHelper",
        user_ctrl,
        f"{user_ctrl}::UserController",
        f"{user_ctrl}::UserController.getUser",
        app_main,
        f"{app_main}::AppMain",
        f"{app_main}::AppMain.main",
        test_file,
        f"{test_file}::UserServiceTest",
        f"{test_file}::UserServiceTest.testFindUser",
    }
    assert expected_ids.issubset(nodes_by_id)
    assert nodes_by_id[f"{user_model}::User"].kind == NodeKind.CLASS
    assert nodes_by_id[f"{user_svc}::UserService.find(String)"].kind == NodeKind.FUNCTION
    assert nodes_by_id[f"{user_svc}::UserService.find(String,boolean)"].kind == NodeKind.FUNCTION


def test_java_imports_heritage_calls_complexity_and_flags() -> None:
    parser = JavaParser()
    result = parser.parse_directory(JAVA_REPO)
    nodes_by_id = {n.id: n for n in result.nodes}
    edge_triples = {(e.source_id, e.target_id, e.kind) for e in result.edges}

    user_svc = "src/main/java/com/acme/service/UserService.java"
    base_svc = "src/main/java/com/acme/service/BaseService.java"
    repo_iface = "src/main/java/com/acme/service/Repository.java"
    user_ctrl = "src/main/java/com/acme/web/UserController.java"
    app_main = "src/main/java/com/acme/AppMain.java"
    user_model = "src/main/java/com/acme/model/User.java"
    test_file = "src/test/java/com/acme/UserServiceTest.java"

    # Explicit import + wildcard import
    assert (user_svc, f"{user_model}::User", EdgeKind.IMPORTS) in edge_triples
    assert (user_ctrl, f"{user_svc}::UserService", EdgeKind.IMPORTS) in edge_triples

    # Heritage (extends / implements via same-package implicit visibility)
    assert (f"{user_svc}::UserService", f"{base_svc}::BaseService", EdgeKind.CALLS) in edge_triples
    assert (f"{user_svc}::UserService", f"{repo_iface}::Repository", EdgeKind.CALLS) in edge_triples

    # Arity-matched overloaded calls + constructor calls + field/local var type resolution
    assert (
        f"{user_svc}::UserService.find(String)",
        f"{base_svc}::BaseService.normalize",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        f"{user_svc}::UserService.find(String,boolean)",
        f"{user_svc}::UserService.find(String)",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        f"{user_ctrl}::UserController.getUser",
        f"{user_svc}::UserService.find(String,boolean)",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        f"{app_main}::AppMain.main",
        f"{user_ctrl}::UserController.getUser",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        f"{test_file}::UserServiceTest.testFindUser",
        f"{user_svc}::UserService.UserService()",
        EdgeKind.CALLS,
    ) in edge_triples
    assert (
        f"{test_file}::UserServiceTest.testFindUser",
        f"{user_svc}::UserService.find(String)",
        EdgeKind.CALLS,
    ) in edge_triples

    # Complexity & snippet cap
    assert nodes_by_id[f"{user_svc}::UserService.scoreUser"].complexity >= 10
    for edge in result.edges:
        assert len(edge.snippet) <= MAX_SNIPPET_LEN

    # Entrypoint & test flags
    assert nodes_by_id[app_main].is_entrypoint is True
    assert nodes_by_id[f"{app_main}::AppMain.main"].is_entrypoint is True
    assert nodes_by_id[user_ctrl].is_entrypoint is True
    assert nodes_by_id[f"{user_ctrl}::UserController"].is_entrypoint is True
    assert nodes_by_id[f"{user_ctrl}::UserController.getUser"].is_entrypoint is True
    assert nodes_by_id[test_file].is_test is True
    assert nodes_by_id[f"{test_file}::UserServiceTest.testFindUser"].is_test is True
    assert nodes_by_id[user_svc].is_test is False


def test_java_syntax_error_and_sqlite_save(tmp_path: Path) -> None:
    (tmp_path / "Broken.java").write_text(
        "package com.err;\npublic class Broken {\n  public void ok() {}\n  public void bad( {\n}\n",
        encoding="utf-8",
    )
    parser = JavaParser()
    result = parser.parse_directory(tmp_path)
    assert len(result.errors) == 1
    assert result.errors[0].file_path == "Broken.java"
    assert "Broken.java" in {n.id for n in result.nodes}

    with GraphStore(tmp_path / "java.db") as store:
        store.save_graph(RepoMeta(repo_name="java-err"), result)
        nc, _ec = store.counts()
        assert nc >= 1
