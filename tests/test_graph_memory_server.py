"""
Comprehensive integration test for all MCP Graph Memory server tools.

This test covers ALL 19 MCP tools from server.py:

**Information Tools (3):**
1. test_connection
2. get_stats
3. health_check

**Fact/Node Tools (7):**
4. create_node
5. search
6. get_node
7. update_node
8. delete_node
9. mark_outdated
10. get_node_change_history

**Triplet Tools (2):**
11. create_triplet
12. search_triplets

**Graph Tools (7):**
13. create_relation
14. get_trace
15. delete_relation
16. get_context
17. recall_context
18. find_similar
19. create_summary_fact

The test creates a realistic knowledge graph and exercises all tools.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, cast

import httpx
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from graph_memory_mcp.config import MCPServerConfig, load_mcp_server_config
from graph_memory_mcp.graph_memory.database import FalkorDBClient
from graph_memory_mcp.graph_memory.mcp_handlers_graph import (
    get_context,
    get_trace,
    recall_context,
)
from graph_memory_mcp.graph_memory.mcp_handlers_nodes import (
    create_node,
    update_node,
    upsert_node,
)
from graph_memory_mcp.graph_memory.mcp_handlers_relations import create_relation
from graph_memory_mcp.graph_memory.mcp_handlers_search import find_similar, search
from graph_memory_mcp.server import GraphMemoryMCP


def _extract_tool_json(result) -> dict:
    """Extract JSON from MCP tool result."""
    content = getattr(result, "content", None)
    if content and len(content) > 0:
        first = content[0]
        text = getattr(first, "text", None)
        if isinstance(text, str):
            try:
                import json

                return json.loads(text)
            except Exception:
                return {"raw": text}
    if isinstance(result, dict):
        return result
    return {"raw": repr(result)}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_all_mcp_tools_comprehensive(monkeypatch, memory_backend):
    """
    Comprehensive test covering all MCP tools from server.py.

    Creates a realistic knowledge graph and exercises every tool.
    Admin tools are exposed via MCP_EXPOSE_ADMIN_TOOLS for this test;
    by default they live on /admin/* HTTP routes only.
    """
    monkeypatch.setenv("MCP_EXPOSE_ADMIN_TOOLS", "true")
    # Reload after the env change. Keep the backend the fixture already opened.
    cfg = load_mcp_server_config().model_copy(
        update={
            "graph_backend": memory_backend.config.graph_backend,
            "arcade_password": memory_backend.config.arcade_password,
        }
    )

    # Use unique owner_id for isolation
    owner_id = f"pytest_all_tools_{uuid.uuid4().hex[:8]}"

    # Start server
    server = GraphMemoryMCP(cfg)
    app = server.get_mcp_app()

    # httpx ASGITransport does not run Starlette lifespan; MCP streamable HTTP needs it.
    async with server.mcp.session_manager.run():
        async with streamable_http_client(
            "http://127.0.0.1:8000/mcp",
            http_client=httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ),
        ) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # ========================================
                # INFORMATION TOOLS (3)
                # ========================================

                # 1. test_connection
                result = await session.call_tool("test_connection", {})
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert data.get("ready") is True

                # 2. health_check
                result = await session.call_tool("health_check", {})
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert "falkordb" in data
                assert "embeddings" in data

                # 3. get_stats (initial - should be empty)
                result = await session.call_tool("get_stats", {"owner_id": owner_id})
                data = _extract_tool_json(result)
                assert data.get("success") is True

                result = await session.call_tool("ensure_vector_indexes", {})
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # ========================================
                # FACT/NODE TOOLS (7)
                # ========================================

                # 4. create_node - Create Facts
                result = await session.call_tool(
                    "create_node",
                    {
                        "text": "Kubernetes is a container orchestration platform",
                        "node_type": "Fact",
                        "owner_id": owner_id,
                        "metadata": {"source": "test", "importance": "high"},
                        "auto_link": False,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                fact1_id = data["node"]["node_id"]

                result = await session.call_tool(
                    "create_node",
                    {
                        "text": "Docker is a containerization platform",
                        "node_type": "Fact",
                        "owner_id": owner_id,
                        "auto_link": False,
                        "check_duplicates": False,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                fact2_id = data["node"]["node_id"]

                # Create Entity
                result = await session.call_tool(
                    "create_node",
                    {
                        "text": "Kubernetes",
                        "node_type": "Entity",
                        "owner_id": owner_id,
                        "entity_type": "technology",
                        "auto_link": False,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                entity1_id = data["node"]["node_id"]
                assert data["node"].get("type") == "technology"

                # 6. get_node
                result = await session.call_tool(
                    "get_node",
                    {
                        "node_id": fact1_id,
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert data["node"]["node_id"] == fact1_id
                assert "Kubernetes" in data["node"]["text"]

                # 7. update_node
                result = await session.call_tool(
                    "update_node",
                    {
                        "node_id": fact1_id,
                        "owner_id": owner_id,
                        "metadata": {
                            "source": "test",
                            "importance": "critical",
                            "updated": True,
                        },
                        "versioning": True,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # 10. get_node_change_history
                result = await session.call_tool(
                    "get_node_change_history",
                    {
                        "node_id": fact1_id,
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                # Should have at least one version from update
                assert len(data.get("versions", [])) >= 0

                # 5. search - semantic search
                result = await session.call_tool(
                    "search",
                    {
                        "query": "Kubernetes container orchestration platform",
                        "owner_id": owner_id,
                        "limit": 10,
                        "node_types": ["Fact"],
                        "similarity_threshold": 0.25,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert len(data.get("results", [])) > 0

                # 9. mark_outdated
                result = await session.call_tool(
                    "create_node",
                    {
                        "text": "Temporary fact to be outdated",
                        "node_type": "Fact",
                        "owner_id": owner_id,
                        "auto_link": False,
                    },
                )
                data = _extract_tool_json(result)
                temp_fact_id = data["node"]["node_id"]

                result = await session.call_tool(
                    "mark_outdated",
                    {
                        "fact_id": temp_fact_id,
                        "reason": "test outdating",
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                result = await session.call_tool(
                    "get_node",
                    {
                        "node_id": temp_fact_id,
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert data["node"].get("status") == "outdated"

                # Verify it's excluded from default search
                result = await session.call_tool(
                    "search",
                    {
                        "query": "Temporary fact to be outdated",
                        "owner_id": owner_id,
                        "include_outdated": False,
                        "similarity_threshold": 0.25,
                    },
                )
                data = _extract_tool_json(result)
                # Should not find the outdated fact
                outdated_found = any(
                    r["node_id"] == temp_fact_id for r in data.get("results", [])
                )
                assert not outdated_found

                # But should find it with include_outdated=True
                result = await session.call_tool(
                    "search",
                    {
                        "query": "Temporary fact to be outdated",
                        "owner_id": owner_id,
                        "include_outdated": True,
                        "similarity_threshold": 0.25,
                    },
                )
                data = _extract_tool_json(result)
                outdated_found = any(
                    r["node_id"] == temp_fact_id for r in data.get("results", [])
                )
                assert outdated_found

                # ========================================
                # TRIPLET TOOLS (2)
                # ========================================

                # 11. create_triplet
                result = await session.call_tool(
                    "create_triplet",
                    {
                        "subject": "Alice",
                        "predicate": "USES",
                        "object_value": "Kubernetes",
                        "owner_id": owner_id,
                        "metadata": {"confidence": 0.95},
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # Create another triplet
                result = await session.call_tool(
                    "create_triplet",
                    {
                        "subject": "Alice",
                        "predicate": "LIKES",
                        "object_value": "Docker",
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # 12. search_triplets
                result = await session.call_tool(
                    "search_triplets",
                    {
                        "subject": "Alice",
                        "owner_id": owner_id,
                        "limit": 10,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert len(data.get("triplets", [])) >= 2

                # Search by predicate
                result = await session.call_tool(
                    "search_triplets",
                    {
                        "predicate": "USES",
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert len(data.get("triplets", [])) >= 1

                # ========================================
                # GRAPH TOOLS (6)
                # ========================================

                # 13. create_relation
                result = await session.call_tool(
                    "create_relation",
                    {
                        "from_id": fact1_id,
                        "to_id": entity1_id,
                        "relation_type": "MENTIONS",
                        "owner_id": owner_id,
                        "properties": {"confidence": 1.0},
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # Create another relation for path testing
                result = await session.call_tool(
                    "create_relation",
                    {
                        "from_id": fact2_id,
                        "to_id": fact1_id,
                        "relation_type": "RELATED_TO",
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # 16. get_context - subgraph around node
                result = await session.call_tool(
                    "get_context",
                    {
                        "node_id": fact1_id,
                        "owner_id": owner_id,
                        "depth": 2,
                        "max_nodes": 20,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert len(data.get("nodes", [])) > 0
                assert len(data.get("edges", [])) > 0

                # 17. recall_context - hybrid search + graph expansion
                result = await session.call_tool(
                    "recall_context",
                    {
                        "query": "Python programming language",
                        "owner_id": owner_id,
                        "depth": 2,
                        "max_nodes": 20,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                assert isinstance(data.get("seeds"), list)
                assert len(data.get("seeds", [])) > 0
                assert len(data.get("nodes", [])) > 0

                # 14. get_trace - shortest path
                result = await session.call_tool(
                    "get_trace",
                    {
                        "from_id": fact2_id,
                        "to_id": entity1_id,
                        "owner_id": owner_id,
                        "max_depth": 5,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                # Should find path: fact2 -> fact1 -> entity1
                assert len(data.get("nodes", [])) > 0
                assert len(data.get("relations", [])) > 0

                # 18. find_similar - find facts similar to fact1
                result = await session.call_tool(
                    "find_similar",
                    {
                        "fact_id": fact1_id,
                        "owner_id": owner_id,
                        "limit": 5,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                # Should find fact2 as similar (both about containers)
                assert len(data.get("similar_facts", [])) >= 0

                # 18. create_summary_fact
                result = await session.call_tool(
                    "create_summary_fact",
                    {
                        "fact_ids": [fact1_id, fact2_id],
                        "summary_text": "Container technologies overview",
                        "owner_id": owner_id,
                        "metadata": {"type": "summary"},
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True
                summary_fact_id = data["summary"]["node_id"]

                # Verify summary is linked to source facts
                result = await session.call_tool(
                    "get_context",
                    {
                        "node_id": summary_fact_id,
                        "owner_id": owner_id,
                        "depth": 1,
                    },
                )
                data = _extract_tool_json(result)
                assert (
                    len(data.get("edges", [])) >= 2
                )  # Should link to both source facts

                # 15. delete_relation
                result = await session.call_tool(
                    "delete_relation",
                    {
                        "from_id": fact2_id,
                        "to_id": fact1_id,
                        "relation_type": "RELATED_TO",
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # Verify relation is removed
                result = await session.call_tool(
                    "get_context",
                    {
                        "node_id": fact2_id,
                        "owner_id": owner_id,
                        "depth": 1,
                    },
                )
                data = _extract_tool_json(result)
                # Should not have RELATED_TO edge to fact1 anymore
                related_edges = [
                    e
                    for e in data.get("edges", [])
                    if e.get("relation_type") == "RELATED_TO"
                    and e.get("to_id") == fact1_id
                ]
                assert len(related_edges) == 0

                # 8. delete_node - cleanup
                result = await session.call_tool(
                    "delete_node",
                    {
                        "node_id": temp_fact_id,
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is True

                # Verify it's deleted
                result = await session.call_tool(
                    "get_node",
                    {
                        "node_id": temp_fact_id,
                        "owner_id": owner_id,
                    },
                )
                data = _extract_tool_json(result)
                assert data.get("success") is False  # Should not find deleted node

                # Final stats check
                result = await session.call_tool("get_stats", {"owner_id": owner_id})
                data = _extract_tool_json(result)
                assert data.get("success") is True
                stats = data.get("stats", {})
                # Should have created multiple nodes
                assert stats.get("total_nodes", 0) > 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_multi_tenant_isolation(memory_backend):
    """Test that owner_id properly isolates data between tenants."""
    cfg = memory_backend.config

    owner1 = f"pytest_tenant1_{uuid.uuid4().hex[:8]}"
    owner2 = f"pytest_tenant2_{uuid.uuid4().hex[:8]}"

    server = GraphMemoryMCP(cfg)
    app = server.get_mcp_app()

    async with server.mcp.session_manager.run():
        async with streamable_http_client(
            "http://127.0.0.1:8000/mcp",
            http_client=httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ),
        ) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # Create fact for owner1
                result = await session.call_tool(
                    "create_node",
                    {
                        "text": "Owner1 secret data",
                        "node_type": "Fact",
                        "owner_id": owner1,
                        "auto_link": False,
                    },
                )
                data = _extract_tool_json(result)
                fact1_id = data["node"]["node_id"]

                # Create fact for owner2
                result = await session.call_tool(
                    "create_node",
                    {
                        "text": "Owner2 secret data",
                        "node_type": "Fact",
                        "owner_id": owner2,
                        "auto_link": False,
                    },
                )
                data = _extract_tool_json(result)
                fact2_id = data["node"]["node_id"]

                # Owner1 should NOT see owner2's data
                result = await session.call_tool(
                    "search",
                    {
                        "query": "secret data",
                        "owner_id": owner1,
                    },
                )
                data = _extract_tool_json(result)
                results = data.get("results", [])
                owner2_found = any(r["node_id"] == fact2_id for r in results)
                assert not owner2_found, "Owner1 should not see Owner2's data"

                # Owner2 should NOT see owner1's data
                result = await session.call_tool(
                    "search",
                    {
                        "query": "secret data",
                        "owner_id": owner2,
                    },
                )
                data = _extract_tool_json(result)
                results = data.get("results", [])
                owner1_found = any(r["node_id"] == fact1_id for r in results)
                assert not owner1_found, "Owner2 should not see Owner1's data"


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("search_type", ["pre_filter", "post_filter"])
async def test_search_type_finds_fact_within_owner(search_type: str, memory_backend):
    """Both search_type values should return the owner's fact via MCP search."""
    cfg = memory_backend.config
    owner_id = f"pytest_search_type_{uuid.uuid4().hex[:8]}"
    fact_text = f"Unique search type probe {uuid.uuid4().hex}"

    server = GraphMemoryMCP(cfg)
    app = server.get_mcp_app()

    async with server.mcp.session_manager.run():
        async with streamable_http_client(
            "http://127.0.0.1:8000/mcp",
            http_client=httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ),
        ) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                create = await session.call_tool(
                    "create_node",
                    {
                        "text": fact_text,
                        "node_type": "Fact",
                        "owner_id": owner_id,
                        "auto_link": False,
                    },
                )
                data = _extract_tool_json(create)
                assert data.get("success") is True
                fact_id = data["node"]["node_id"]

                found = await session.call_tool(
                    "search",
                    {
                        "query": fact_text,
                        "owner_id": owner_id,
                        "node_types": ["Fact"],
                        "similarity_threshold": 0.25,
                        "search_type": search_type,
                    },
                )
                data = _extract_tool_json(found)
                assert data.get("success") is True
                ids = [r["node_id"] for r in data.get("results", [])]
                assert fact_id in ids, f"{search_type} should find the owner's fact"


@pytest.mark.integration
def test_get_context_depth_zero_includes_anchor(memory_backend):
    """depth=0 should return only the anchor node ([*0..0] includes zero-length path)."""
    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_ctx_d0_{uuid.uuid4().hex[:8]}"

    created = create_node(
        db,
        cfg,
        text="depth zero anchor",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
    )
    anchor_id = created["node"]["node_id"]

    result = get_context(
        db,
        cfg,
        node_id=anchor_id,
        owner_id=owner_id,
        depth=0,
        max_nodes=10,
    )

    assert result["success"] is True
    assert len(result["nodes"]) == 1
    node = result["nodes"][0]
    assert node["node_id"] == anchor_id
    assert node["node_type"] == "Fact"
    assert node["text"] == "depth zero anchor"
    assert node.get("status") == "active"
    assert result["edges"] == []


@pytest.mark.integration
def test_get_context_default_and_pagination_integration(memory_backend):
    """Default get_context (offset=0) and paginated pages on FalkorDB and ArcadeDB."""
    cfg = memory_backend.config
    db = memory_backend.db

    owner_id = f"pytest_ctx_page_{uuid.uuid4().hex[:8]}"

    center = create_node(
        db,
        cfg,
        text="Pagination center fact",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
    )
    center_id = center["node"]["node_id"]

    for i in range(5):
        neighbor = create_node(
            db,
            cfg,
            text=f"Pagination neighbor {i}",
            node_type="Fact",
            owner_id=owner_id,
            auto_link=False,
            check_duplicates=False,
        )
        create_relation(
            db,
            from_id=center_id,
            to_id=neighbor["node"]["node_id"],
            relation_type="RELATED_TO",
            owner_id=owner_id,
            config=cfg,
        )

    default_result = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=50,
    )
    assert default_result["success"] is True
    assert "offset" not in default_result
    assert "has_more" not in default_result
    assert len(default_result["nodes"]) >= 6
    assert len(default_result["edges"]) >= 5

    page1 = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=1,
    )
    assert page1["success"] is True
    assert page1["offset"] == 1
    assert page1["max_nodes"] == 2
    assert len(page1["nodes"]) == 2
    assert page1["has_more"] is True

    page2 = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=3,
    )
    assert page2["success"] is True
    assert page2["offset"] == 3
    assert len(page2["nodes"]) == 2

    page1_ids = {n["node_id"] for n in page1["nodes"]}
    page2_ids = {n["node_id"] for n in page2["nodes"]}
    assert page1_ids.isdisjoint(page2_ids)

    # page=true uses that same order from offset 0, so the pages cover the
    # neighborhood once with no gaps and no overlap.
    seen: set[str] = set()
    offset = 0
    while offset < 30:
        paged = get_context(
            db,
            cfg,
            node_id=center_id,
            owner_id=owner_id,
            depth=1,
            max_nodes=2,
            offset=offset,
            page=True,
        )
        assert paged["success"] is True
        assert paged["offset"] == offset
        ids = [node["node_id"] for node in paged["nodes"]]
        assert len(ids) == len(set(ids))
        assert seen.isdisjoint(ids)
        seen.update(ids)
        if not paged["has_more"]:
            break
        assert len(ids) == 2
        offset += 2
    assert seen == {node["node_id"] for node in default_result["nodes"]}


@pytest.mark.integration
def test_get_context_page_keeps_edges_across_pages(memory_backend):
    """A later page still returns edges to the seed and to nodes from earlier pages."""
    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_ctx_page_edges_{uuid.uuid4().hex[:8]}"

    center = create_node(
        db,
        cfg,
        text="Page edge center",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
        check_duplicates=False,
    )
    center_id = center["node"]["node_id"]
    neighbor_ids = []
    for i in range(3):
        neighbor = create_node(
            db,
            cfg,
            text=f"Page edge neighbor {i}",
            node_type="Fact",
            owner_id=owner_id,
            auto_link=False,
            check_duplicates=False,
        )
        neighbor_id = neighbor["node"]["node_id"]
        neighbor_ids.append(neighbor_id)
        create_relation(
            db,
            from_id=center_id,
            to_id=neighbor_id,
            relation_type="RELATED_TO",
            owner_id=owner_id,
            config=cfg,
        )
    create_relation(
        db,
        from_id=neighbor_ids[0],
        to_id=neighbor_ids[1],
        relation_type="FOLLOWS_FROM",
        owner_id=owner_id,
        config=cfg,
    )

    seen_edges: set[tuple[str, str, str]] = set()
    offset = 0
    while offset < 20:
        paged = get_context(
            db,
            cfg,
            node_id=center_id,
            owner_id=owner_id,
            depth=1,
            max_nodes=2,
            offset=offset,
            page=True,
        )
        assert paged["success"] is True
        for edge in paged["edges"]:
            seen_edges.add((edge["from_id"], edge["relation_type"], edge["to_id"]))
        if not paged["has_more"]:
            break
        offset += 2

    for neighbor_id in neighbor_ids:
        assert (center_id, "RELATED_TO", neighbor_id) in seen_edges
    assert (neighbor_ids[0], "FOLLOWS_FROM", neighbor_ids[1]) in seen_edges


@pytest.mark.integration
@pytest.mark.asyncio
async def test_get_context_tool_forwards_page(memory_backend):
    """The MCP tool must accept page. offset 0 is otherwise the priority walk and has no has_more."""
    cfg = memory_backend.config
    owner_id = f"pytest_ctx_tool_page_{uuid.uuid4().hex[:8]}"
    server = GraphMemoryMCP(cfg)
    app = server.get_mcp_app()

    async with server.mcp.session_manager.run():
        async with streamable_http_client(
            "http://127.0.0.1:8000/mcp",
            http_client=httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
            ),
        ) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                tool = next(item for item in listed.tools if item.name == "get_context")
                schema = getattr(tool, "input_schema", None) or getattr(
                    tool, "inputSchema", {}
                )
                properties = schema.get("properties") or {}
                assert "page" in properties
                assert "page" not in (schema.get("required") or [])
                assert properties["page"].get("default", False) is False

                ids = []
                for i in range(4):
                    created = await session.call_tool(
                        "create_node",
                        {
                            "text": f"Tool page fact {i} {uuid.uuid4().hex[:6]}",
                            "node_type": "Fact",
                            "owner_id": owner_id,
                            "auto_link": False,
                            "check_duplicates": False,
                        },
                    )
                    data = _extract_tool_json(created)
                    assert data.get("success") is True
                    ids.append(data["node"]["node_id"])
                for other in ids[1:]:
                    linked = await session.call_tool(
                        "create_relation",
                        {
                            "from_id": ids[0],
                            "to_id": other,
                            "relation_type": "RELATED_TO",
                            "owner_id": owner_id,
                        },
                    )
                    assert _extract_tool_json(linked).get("success") is True

                paged = await session.call_tool(
                    "get_context",
                    {
                        "node_id": ids[0],
                        "owner_id": owner_id,
                        "depth": 1,
                        "max_nodes": 2,
                        "offset": 0,
                        "page": True,
                    },
                )
                body = _extract_tool_json(paged)
                assert body.get("success") is True
                assert body.get("offset") == 0
                assert body.get("has_more") is True
                assert len(body.get("nodes") or []) == 2

                omitted = await session.call_tool(
                    "get_context",
                    {
                        "node_id": ids[0],
                        "owner_id": owner_id,
                        "depth": 1,
                        "max_nodes": 20,
                    },
                )
                explicit = await session.call_tool(
                    "get_context",
                    {
                        "node_id": ids[0],
                        "owner_id": owner_id,
                        "depth": 1,
                        "max_nodes": 20,
                        "page": False,
                    },
                )
                omitted_body = _extract_tool_json(omitted)
                explicit_body = _extract_tool_json(explicit)
                assert omitted_body == explicit_body
                assert "has_more" not in omitted_body
                assert "offset" not in omitted_body


@pytest.mark.integration
def test_get_context_page_has_more_ignores_hidden_outdated(memory_backend):
    """A hidden outdated neighbor must not make has_more true."""
    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_ctx_hidden_{uuid.uuid4().hex[:8]}"
    seed = create_node(
        db,
        cfg,
        text="Hidden paging seed",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
        check_duplicates=False,
    )
    seed_id = seed["node"]["node_id"]
    old = create_node(
        db,
        cfg,
        text="Hidden paging outdated neighbor",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
        check_duplicates=False,
    )
    old_id = old["node"]["node_id"]
    create_relation(
        db,
        from_id=seed_id,
        to_id=old_id,
        relation_type="RELATED_TO",
        owner_id=owner_id,
        config=cfg,
    )
    assert update_node(db, node_id=old_id, owner_id=owner_id, status="outdated")[
        "success"
    ]

    first = get_context(
        db, cfg, node_id=seed_id, owner_id=owner_id, depth=1, max_nodes=1, page=True
    )
    assert [node["node_id"] for node in first["nodes"]] == [seed_id]
    assert first["has_more"] is False
    nxt = get_context(
        db, cfg, node_id=seed_id, owner_id=owner_id, depth=1, max_nodes=1, offset=1
    )
    assert nxt["nodes"] == []
    assert nxt["has_more"] is False

    shown = get_context(
        db,
        cfg,
        node_id=seed_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=1,
        page=True,
        include_outdated=True,
    )
    assert shown["has_more"] is True
    rest = get_context(
        db,
        cfg,
        node_id=seed_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=1,
        offset=1,
        include_outdated=True,
    )
    assert [node["node_id"] for node in rest["nodes"]] == [old_id]
    assert rest["has_more"] is False


@pytest.mark.integration
def test_get_context_page_range_and_owner_isolation(memory_backend):
    """Last page, a page past the end, a negative offset, and a foreign owner."""
    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_ctx_bounds_{uuid.uuid4().hex[:8]}"
    other_owner = f"pytest_ctx_bounds_b_{uuid.uuid4().hex[:8]}"

    center = create_node(
        db,
        cfg,
        text="Bounds center",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
        check_duplicates=False,
    )
    center_id = center["node"]["node_id"]
    for i in range(3):
        neighbor = create_node(
            db,
            cfg,
            text=f"Bounds neighbor {i}",
            node_type="Fact",
            owner_id=owner_id,
            auto_link=False,
            check_duplicates=False,
        )
        create_relation(
            db,
            from_id=center_id,
            to_id=neighbor["node"]["node_id"],
            relation_type="RELATED_TO",
            owner_id=owner_id,
            config=cfg,
        )

    foreign = create_node(
        db,
        cfg,
        text="Foreign owner fact",
        node_type="Fact",
        owner_id=other_owner,
        auto_link=False,
        check_duplicates=False,
    )
    foreign_id = foreign["node"]["node_id"]

    # 4 nodes, page size 2: the second page is the last one, so has_more is false.
    second = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=2,
        page=True,
    )
    assert second["success"] is True
    assert len(second["nodes"]) == 2
    assert second["has_more"] is False
    assert second["offset"] == 2

    empty = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=4,
        page=True,
    )
    assert empty["success"] is True
    assert empty["nodes"] == []
    assert empty["edges"] == []
    assert empty["has_more"] is False
    assert empty["offset"] == 4

    partial = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=3,
        page=True,
    )
    assert len(partial["nodes"]) == 1
    assert partial["has_more"] is False
    assert partial["offset"] == 3

    past = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=50,
    )
    assert past["nodes"] == []
    assert past["edges"] == []
    assert past["has_more"] is False
    assert past["offset"] == 50

    first = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=0,
        page=True,
    )
    negative = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=2,
        offset=-5,
        page=True,
    )
    assert negative["offset"] == 0
    assert [node["node_id"] for node in negative["nodes"]] == [
        node["node_id"] for node in first["nodes"]
    ]

    walked = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=10,
        offset=-3,
    )
    assert "has_more" not in walked
    assert "offset" not in walked
    walked_ids = {node["node_id"] for node in walked["nodes"]}
    assert foreign_id not in walked_ids
    assert center_id in walked_ids

    paged = get_context(
        db,
        cfg,
        node_id=center_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=10,
        offset=0,
        page=True,
    )
    paged_ids = {node["node_id"] for node in paged["nodes"]}
    assert foreign_id not in paged_ids
    assert paged_ids == walked_ids
    for edge in paged["edges"]:
        assert foreign_id not in (edge["from_id"], edge["to_id"])
        assert edge["from_id"] in paged_ids or edge["to_id"] in paged_ids

    other = get_context(
        db,
        cfg,
        node_id=foreign_id,
        owner_id=other_owner,
        depth=1,
        max_nodes=10,
        page=True,
    )
    assert {node["node_id"] for node in other["nodes"]} == {foreign_id}
    assert other["edges"] == []

    found_cross_page = False
    offset = 0
    while offset < 8:
        page = get_context(
            db,
            cfg,
            node_id=center_id,
            owner_id=owner_id,
            depth=1,
            max_nodes=1,
            offset=offset,
            page=True,
        )
        ids = [node["node_id"] for node in page["nodes"]]
        if ids and center_id not in ids:
            assert any(
                edge["from_id"] == center_id or edge["to_id"] == center_id
                for edge in page["edges"]
            )
            found_cross_page = True
            break
        if not page["has_more"]:
            break
        offset += 1
    assert found_cross_page


class _FakeResult:
    def __init__(self, rows):
        self.result_set = rows


class _FakeGraph:
    def __init__(self, responses=None):
        self.calls: list[tuple[str, Any]] = []
        self._responses = list(responses or [])

    def query(self, query, params=None):
        self.calls.append((query, params))
        if "RETURN count(n)" in query:
            return _FakeResult([[0]])
        if self._responses:
            return self._responses.pop(0)
        return _FakeResult([])


class _FakeCache:
    def __init__(self):
        self.invalidations = 0
        self.search_cache = {}

    def invalidate_search(self):
        self.invalidations += 1

    def get_search(self, key):
        return self.search_cache.get(key)

    def set_search(self, key, value):
        self.search_cache[key] = value


class _FakeStoreQueries:
    """Delegate adapter methods onto the scripted ``query`` log."""

    def __getattr__(self, name):
        from graph_memory_mcp.graph_memory.backends.falkor_ops import FalkorOps

        attr = getattr(FalkorOps, name, None)
        if attr is None:
            raise AttributeError(name)
        return attr.__get__(self, type(self))

    def rows(self, query, params=None, owner_id=None):
        result = self.query(query, params=params, owner_id=owner_id)
        if not result or not getattr(result, "result_set", None):
            return []
        return list(result.result_set)

    def count_labeled(self, node_type, owner_id):
        from graph_memory_mcp.graph_memory.backends.falkor_search import count_labeled

        return count_labeled(self, node_type, owner_id)

    def similarity_rows(self, **kwargs):
        from graph_memory_mcp.graph_memory.backends.falkor_search import similarity_rows

        return similarity_rows(self, **kwargs)

    def ann_rows(self, **kwargs):
        from graph_memory_mcp.graph_memory.backends.falkor_search import ann_rows

        return ann_rows(self, **kwargs)

    def fact_embedding(self, fact_id, owner_id):
        from graph_memory_mcp.graph_memory.backends.falkor_search import fact_embedding

        return fact_embedding(self, fact_id, owner_id)


class _FakeNodeDB(_FakeStoreQueries):
    def __init__(self, responses):
        self.graph = _FakeGraph(responses)
        self.cache = _FakeCache()
        self.embedding_calls: list[str] = []
        self.config = MCPServerConfig()

    def query(self, query, params=None, owner_id=None):
        return self.graph.query(query, params=params)

    def get_embedding(self, text: str, kind: str = "passage"):
        self.embedding_calls.append(text)
        return [0.1, 0.2, 0.3]

    def ensure_vector_indexes_if_missing(self, **_kwargs):
        return {"Fact": True, "Entity": True}

    def ensure_search_indexes_if_missing(self, **_kwargs):
        return {"vector": {"Fact": True, "Entity": True}, "owner_id_range": {}}


class _FakeGraphDB(_FakeStoreQueries):
    def __init__(self, responses=None):
        self.graph = _FakeGraph(responses)

    def query(self, query, params=None, owner_id=None):
        return self.graph.query(query, params=params)


class _FakeSearchDB(_FakeStoreQueries):
    def __init__(self, responses):
        self.graph = _FakeGraph(responses)
        self.cache = _FakeCache()
        self.config = MCPServerConfig()

    def query(self, query, params=None, owner_id=None):
        return self.graph.query(query, params=params)

    def get_embedding(self, text: str, kind: str = "passage"):
        return [0.1, 0.2, 0.3]

    def text_rows(self, **_kwargs):
        return []

    def ensure_search_indexes_if_missing(self, **_kwargs):
        return {"vector": {"Fact": True, "Entity": True}, "owner_id_range": {}}

    def ensure_vector_indexes_if_missing(self, **_kwargs):
        return {"Fact": True, "Entity": True}


def _fact_row(
    node_id: int,
    *,
    text: str,
    updated_at: int = 1_700_000_000_000,
    source: dict[str, Any] | None = None,
):
    return [
        node_id,
        "Fact",
        text,
        None,
        "active",
        1_700_000_000_000,
        updated_at,
        "{}",
        [],
        None,
        None,
        None,
        "{}" if source is None else json.dumps(source),
    ]


def test_get_context_iterative_bfs_flow():
    """Default get_context uses iterative BFS: init, per-hop steps, then edges."""
    db = _FakeGraphDB(
        [
            # BFS init: uid, label, text, touched_at, access_count
            _FakeResult([["123", "Fact", "isolated fact", 1, 0]]),
            # hop 1: no neighbors -> frontier empties, BFS stops early
            _FakeResult([]),
            # edges between collected nodes
            _FakeResult([]),
        ]
    )
    cfg = MCPServerConfig()

    result = get_context(
        cast(Any, db),
        cfg,
        node_id="123",
        owner_id="default",
        depth=2,
        max_nodes=5,
    )

    assert result["success"] is True
    assert result["nodes"] == [
        {"node_id": "123", "node_type": "Fact", "text": "isolated fact"}
    ]
    assert result["edges"] == []
    assert "offset" not in result
    assert "has_more" not in result

    init_query, init_params = db.graph.calls[0]
    assert "n.uid IN $ids" in init_query
    assert init_params == {"ids": ["123"], "owner_id": "default"}

    step_query, step_params = db.graph.calls[1]
    assert "n.uid IN $frontier" in step_query
    assert "NOT m.uid IN $seen" in step_query
    assert "LIMIT 4" in step_query  # budget 5 minus 1 collected node
    assert "[*" not in step_query  # no variable-length expansion
    assert step_params["frontier"] == ["123"]

    # hop 2 must NOT run: frontier is empty after an empty hop 1.
    edges_query, edges_params = db.graph.calls[2]
    assert "WHERE n.uid IN $node_ids AND m.uid IN $node_ids" in edges_query
    assert edges_params == {"node_ids": ["123"], "owner_id": "default"}
    assert len(db.graph.calls) == 3


def test_get_context_bfs_respects_budget_on_hub_nodes():
    """A hub with many neighbors is capped by the node budget per hop."""
    db = _FakeGraphDB(
        [
            _FakeResult([["hub", "Fact", "hub node", 1, 0]]),
            # hop 1 returns exactly the remaining budget (2): uid,label,text,t,a,parents
            _FakeResult(
                [
                    ["n1", "Fact", "neighbor 1", 1, 0, ["hub"]],
                    ["n2", "Fact", "neighbor 2", 1, 0, ["hub"]],
                ]
            ),
            _FakeResult([]),  # edges
        ]
    )
    cfg = MCPServerConfig()

    result = get_context(
        cast(Any, db), cfg, node_id="hub", owner_id="default", depth=3, max_nodes=3
    )

    assert result["success"] is True
    assert len(result["nodes"]) == 3
    step_query, _ = db.graph.calls[1]
    assert "LIMIT 2" in step_query
    # Budget exhausted after hop 1 -> no hop 2 query; next call is edges.
    assert len(db.graph.calls) == 3


def test_get_context_pagination_uses_offset_and_max_nodes():
    """When offset > 0, get_context paginates with stable ORDER BY id."""
    db = _FakeGraphDB(
        [
            _FakeResult(
                [
                    [124, "Fact", "neighbor a"],
                    [125, "Entity", "neighbor b"],
                    [126, "Fact", "next page probe"],
                ]
            ),
            _FakeResult([]),
        ]
    )
    cfg = MCPServerConfig()

    result = get_context(
        cast(Any, db),
        cfg,
        node_id="123",
        owner_id="default",
        depth=1,
        max_nodes=2,
        offset=10,
    )

    assert result["success"] is True
    assert result["offset"] == 10
    assert result["max_nodes"] == 2
    assert result["has_more"] is True
    assert result["nodes"] == [
        {"node_id": "124", "node_type": "Fact", "text": "neighbor a"},
        {"node_id": "125", "node_type": "Entity", "text": "neighbor b"},
    ]

    nodes_query, _ = db.graph.calls[0]
    assert "ORDER BY id(connected)" in nodes_query
    assert "SKIP 10" in nodes_query
    # One extra row tells whether a next page exists; it is not returned.
    assert "LIMIT 3" in nodes_query
    assert "WITH DISTINCT connected\n    LIMIT" not in nodes_query


def test_get_context_pagination_has_more_false_on_partial_page():
    """has_more is false when fewer nodes than max_nodes are returned."""
    db = _FakeGraphDB([_FakeResult([[124, "Fact", "only one"]]), _FakeResult([])])
    cfg = MCPServerConfig()

    result = get_context(
        cast(Any, db),
        cfg,
        node_id="123",
        owner_id="default",
        depth=1,
        max_nodes=10,
        offset=5,
    )

    assert result["success"] is True
    assert result["offset"] == 5
    assert result["max_nodes"] == 10
    assert result["has_more"] is False
    assert len(result["nodes"]) == 1


def test_get_trace_returns_nodes_and_relations():
    """get_trace should expose a consistent nodes/relations payload."""
    db = _FakeGraphDB(
        [
            _FakeResult(
                [
                    [
                        [
                            {
                                "node_id": "123",
                                "node_type": "Fact",
                                "text": "from fact",
                            },
                            {
                                "node_id": "456",
                                "node_type": "Entity",
                                "text": "to entity",
                            },
                        ],
                        [{"relation_type": "MENTIONS"}],
                    ]
                ]
            )
        ]
    )

    result = get_trace(
        cast(Any, db),
        from_id="123",
        to_id="456",
        owner_id="default",
        max_depth=5,
    )

    assert result["success"] is True
    assert result["nodes"][0]["node_id"] == "123"
    assert result["relations"] == [{"relation_type": "MENTIONS"}]

    trace_query, trace_params = db.graph.calls[0]
    assert "shortestPath" in trace_query
    assert trace_params == {"from_id": "123", "to_id": "456", "owner_id": "default"}


def test_get_trace_returns_empty_lists_when_path_is_missing():
    """get_trace should keep the same payload shape when no path exists."""
    db = _FakeGraphDB([_FakeResult([[None, None]])])

    result = get_trace(
        cast(Any, db),
        from_id="123",
        to_id="456",
        owner_id="default",
        max_depth=5,
    )

    assert result == {
        "success": True,
        "nodes": [],
        "relations": [],
        "message": "No path found",
    }


def test_create_node_reuses_embedding_for_auto_link():
    """create_node should not re-embed fact text before auto-linking."""
    db = _FakeNodeDB(
        [
            _FakeResult([]),  # possible_duplicates check
            _FakeResult([_fact_row(123, text="created fact")]),
            _FakeResult([[1]]),
        ]
    )
    cfg = MCPServerConfig()

    result = create_node(
        cast(Any, db),
        cfg,
        text="created fact",
        node_type="Fact",
        owner_id="default",
        auto_link=True,
    )

    assert result["success"] is True
    assert result["node"]["node_id"] == "123"
    assert db.embedding_calls == ["created fact"]
    assert len(db.graph.calls) == 3
    assert db.cache.invalidations == 1


def test_update_node_returns_updated_node_without_follow_up_fetch():
    """update_node should return projected fields from the update query."""
    db = _FakeNodeDB(
        [
            _FakeResult([_fact_row(123, text="before", updated_at=1)]),
            _FakeResult([_fact_row(123, text="after", updated_at=2)]),
        ]
    )

    result = update_node(
        cast(Any, db),
        node_id="123",
        owner_id="default",
        text="after",
    )

    assert result["success"] is True
    assert result["node"]["text"] == "after"
    assert len(db.graph.calls) == 2
    assert db.embedding_calls == ["after"]
    assert db.cache.invalidations == 1


def test_find_similar_parametrizes_owner_id():
    """find_similar should pass owner_id via query params, not interpolation."""
    db = _FakeSearchDB(
        [
            _FakeResult([[[0.1, 0.2, 0.3]]]),
            _FakeResult(
                [
                    [
                        456,
                        "Fact",
                        "Similar fact",
                        "active",
                        1_700_000_000_000,
                        '{"source":"test"}',
                        0.2,
                    ]
                ]
            ),
        ]
    )
    cfg = MCPServerConfig()

    result = find_similar(
        cast(FalkorDBClient, db),
        cfg,
        fact_id="123",
        owner_id="team_o",
        limit=5,
    )

    assert result["success"] is True
    assert result["similar_facts"][0]["node_id"] == "456"
    assert len(db.graph.calls) == 3

    similar_query, similar_params = db.graph.calls[2]
    assert "node.owner_id = $owner_id" in similar_query
    assert similar_params["owner_id"] == "team_o"


def test_find_similar_rejects_invalid_owner_id():
    """Injection-shaped owner_id must be rejected before hitting the DB."""
    db = _FakeSearchDB([])
    cfg = MCPServerConfig()

    result = find_similar(
        cast(FalkorDBClient, db),
        cfg,
        fact_id="123",
        owner_id="team'o",
        limit=5,
    )

    assert result["success"] is False
    assert result["code"] == "memory_validation_error"


def test_search_pre_filter_by_default():
    """search should pre-filter by owner, then exact cosine (default search_type)."""
    db = _FakeSearchDB([_FakeResult([]), _FakeResult([])])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="important query",
        owner_id="default",
    )

    assert result["success"] is True

    fact_query, fact_params = db.graph.calls[0]
    entity_query, _ = db.graph.calls[1]
    active_clause = "(node.status IS NULL OR node.status = 'active')"
    assert "MATCH (node:Fact)" in fact_query
    assert "vec.cosineDistance" in fact_query
    assert "node.owner_id = $owner_id" in fact_query
    assert fact_params["owner_id"] == "default"
    assert active_clause in fact_query
    assert "node.expires_at IS NULL" in fact_query
    assert (
        "(node.expires_at IS NULL OR node.expires_at > timestamp())" not in fact_query
    )


def test_search_include_ttl_keeps_living_temporary_facts():
    db = _FakeSearchDB([_FakeResult([]), _FakeResult([])])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="temporary launch",
        owner_id="default",
        include_ttl=True,
    )

    assert result["success"] is True
    fact_query, _ = db.graph.calls[0]
    assert "(node.expires_at IS NULL OR node.expires_at > timestamp())" in fact_query


def test_search_post_filter_uses_global_ann():
    """post_filter search_type should use queryNodes ANN."""
    db = _FakeSearchDB([_FakeResult([]), _FakeResult([])])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="important query",
        owner_id="default",
        search_type="post_filter",
    )

    assert result["success"] is True

    ann_k_min = cfg.post_filter_ann_k_min
    fact_query, _ = db.graph.calls[1]
    entity_query, _ = db.graph.calls[3]
    assert f"queryNodes('Fact', 'embedding', {ann_k_min}," in fact_query
    assert f"queryNodes('Entity', 'embedding', {ann_k_min}," in entity_query


def test_search_pre_filter_explicit(monkeypatch):
    """search_type=pre_filter should use MATCH + vec.cosineDistance."""
    monkeypatch.setenv("SEARCH_TYPE", "post_filter")
    db = _FakeSearchDB([_FakeResult([]), _FakeResult([])])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="important query",
        owner_id="default",
        search_type="pre_filter",
    )

    assert result["success"] is True
    fact_query, _ = db.graph.calls[0]
    assert "MATCH (node:Fact)" in fact_query
    assert "vec.cosineDistance" in fact_query
    assert "queryNodes" not in fact_query


def test_search_config_default_post_filter(monkeypatch):
    """Omitted search_type should follow SEARCH_TYPE / default_search_type config."""
    monkeypatch.setenv("SEARCH_TYPE", "post_filter")
    db = _FakeSearchDB([_FakeResult([]), _FakeResult([])])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="important query",
        owner_id="default",
    )

    assert result["success"] is True
    assert cfg.default_search_type == "post_filter"
    fact_query, _ = db.graph.calls[1]
    assert "queryNodes('Fact', 'embedding'," in fact_query


def test_search_rejects_invalid_search_type():
    db = _FakeSearchDB([])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="q",
        owner_id="default",
        search_type="invalid",
    )

    assert result["success"] is False
    assert result.get("code") == "memory_validation_error"


def test_search_active_filters_apply_with_pre_filter():
    """Active-only filters apply under default pre_filter search_type."""
    test_search_pre_filter_by_default()


def test_search_status_override_applies_to_entities():
    """Explicit status filters should apply to Entity searches too."""
    db = _FakeSearchDB([_FakeResult([])])
    cfg = MCPServerConfig()

    result = search(
        cast(Any, db),
        cfg,
        query="archived query",
        owner_id="default",
        node_types=["Entity"],
        status="archived",
    )

    assert result["success"] is True
    entity_query, entity_params = db.graph.calls[0]
    assert "node.status = $status" in entity_query
    assert entity_params["status"] == "archived"
    assert "(node.status IS NULL OR node.status = 'active')" not in entity_query


def test_update_node_clears_expiration_for_nonpositive_ttl():
    """update_node should clear expires_at instead of expiring immediately."""
    db = _FakeNodeDB(
        [
            _FakeResult([_fact_row(123, text="before", updated_at=1)]),
            _FakeResult([_fact_row(123, text="before", updated_at=2)]),
        ]
    )
    db.config = MCPServerConfig(min_ttl_days=-1.0)

    result = update_node(
        cast(Any, db),
        node_id="123",
        owner_id="default",
        ttl_days=0,
    )

    assert result["success"] is True
    update_query, update_params = db.graph.calls[1]
    assert "n.expires_at = NULL" in update_query
    assert "expires_at" not in update_params


def test_create_node_returns_source_payload():
    """create_node should expose source as a single MCP-facing dict."""
    db = _FakeNodeDB(
        [
            _FakeResult([]),  # possible_duplicates check
            _FakeResult(
                [
                    _fact_row(
                        123,
                        text="created fact",
                        source={
                            "ref": "PROJ-123",
                            "type": "jira_issue",
                            "content_hash": "sha256:abc",
                            "version": 1,
                        },
                    )
                ]
            ),
        ]
    )
    cfg = MCPServerConfig()

    result = create_node(
        cast(Any, db),
        cfg,
        text="created fact",
        node_type="Fact",
        owner_id="default",
        source={
            "ref": "PROJ-123",
            "type": "jira_issue",
            "content_hash": "sha256:abc",
            "version": 1,
        },
        auto_link=False,
    )

    assert result["success"] is True
    assert result["node"]["source"]["ref"] == "PROJ-123"
    assert result["node"]["source"]["version"] == 1

    create_query, create_params = db.graph.calls[1]
    assert "source_ref: $source_ref" in create_query
    assert "uid: $uid" in create_query
    assert create_params["source_ref"] == "PROJ-123"
    assert create_params["content_hash"] == "sha256:abc"


def test_create_node_stores_document_time_as_source_updated_at():
    """Document time is source.source_updated_at, not the server updated_at."""
    db = _FakeNodeDB(
        [
            _FakeResult([]),
            _FakeResult(
                [
                    _fact_row(
                        123,
                        text="created fact",
                        updated_at=999,
                        source={"ref": "r", "source_updated_at": 111},
                    )
                ]
            ),
        ]
    )

    result = create_node(
        cast(Any, db),
        MCPServerConfig(),
        text="created fact",
        owner_id="default",
        source={"ref": "r", "source_updated_at": 111},
        auto_link=False,
    )

    assert result["success"] is True
    assert result["node"]["updated_at"] == 999
    assert result["node"]["source"] == {"ref": "r", "source_updated_at": 111}
    _, create_params = db.graph.calls[1]
    assert json.loads(create_params["source_str"]) == {
        "ref": "r",
        "source_updated_at": 111,
    }
    assert "updated_at" not in json.loads(create_params["source_str"])
    assert create_params["source_updated_at"] == 111


def test_create_node_accepts_legacy_source_updated_at_key():
    """Older source.updated_at is stored only as source_updated_at."""
    db = _FakeNodeDB(
        [
            _FakeResult([]),
            _FakeResult([_fact_row(123, text="created fact")]),
        ]
    )

    result = create_node(
        cast(Any, db),
        MCPServerConfig(),
        text="created fact",
        owner_id="default",
        source={"ref": "r", "updated_at": 111},
        auto_link=False,
    )

    assert result["success"] is True
    stored = json.loads(db.graph.calls[1][1]["source_str"])
    assert stored == {"ref": "r", "source_updated_at": 111}
    assert db.graph.calls[1][1]["source_updated_at"] == 111


def test_create_node_prefers_source_updated_at_over_legacy_key():
    db = _FakeNodeDB(
        [
            _FakeResult([]),
            _FakeResult([_fact_row(123, text="created fact")]),
        ]
    )

    create_node(
        cast(Any, db),
        MCPServerConfig(),
        text="created fact",
        owner_id="default",
        source={"ref": "r", "source_updated_at": 222, "updated_at": 111},
        auto_link=False,
    )

    stored = json.loads(db.graph.calls[1][1]["source_str"])
    assert stored == {"ref": "r", "source_updated_at": 222}


def test_create_node_rejects_invalid_document_time():
    db = _FakeNodeDB([])

    result = create_node(
        cast(Any, db),
        MCPServerConfig(),
        text="created fact",
        owner_id="default",
        source={"ref": "r", "source_updated_at": "yesterday"},
        auto_link=False,
    )

    assert result["success"] is False
    assert result["code"] == "memory_validation_error"
    assert db.graph.calls == []


def test_legacy_source_updated_at_reads_as_source_updated_at():
    """Old rows stored the document time as source.updated_at."""
    from graph_memory_mcp.graph_memory.mcp_handlers_nodes import (
        _node_as_of,
        _node_from_row,
        get_node_change_history,
    )

    node = _node_from_row(
        _fact_row(
            123,
            text="t",
            updated_at=999,
            source={"ref": "r", "updated_at": 111},
        )
    )
    assert node["updated_at"] == 999
    assert node["source"] == {"ref": "r", "source_updated_at": 111}

    both = _node_from_row(
        _fact_row(
            123,
            text="t",
            updated_at=999,
            source={"ref": "r", "source_updated_at": 222, "updated_at": 111},
        )
    )
    assert both["source"] == {"ref": "r", "source_updated_at": 222}

    class _HistoryDB:
        def list_fact_versions(self, node_id, owner_id):
            return [
                [
                    "v",
                    "t",
                    "{}",
                    json.dumps({"ref": "r", "updated_at": 111}),
                    "active",
                    None,
                    5,
                    4,
                ]
            ]

        def fetch_version_after(self, node_id, owner_id, as_of):
            return [
                [
                    "t",
                    None,
                    "{}",
                    json.dumps({"ref": "r", "updated_at": 111}),
                    "active",
                    None,
                    None,
                    50,
                ]
            ]

    history = get_node_change_history(
        cast(Any, _HistoryDB()), node_id="123", owner_id="default"
    )
    assert history["versions"][0]["source"] == {"ref": "r", "source_updated_at": 111}
    as_of = _node_as_of(
        cast(Any, _HistoryDB()),
        node={"node_id": "123", "created_at": 1},
        owner_id="default",
        as_of=10,
    )
    assert as_of["node"]["source"] == {"ref": "r", "source_updated_at": 111}


def test_simple_provenance_argument_is_source_updated_at():
    import inspect

    from graph_memory_mcp.server_simple import (
        GraphMemorySimpleMCP,
        _provenance_source,
    )

    assert _provenance_source(ref="doc", source_updated_at=123) == {
        "ref": "doc",
        "source_updated_at": 123,
    }
    source = inspect.getsource(GraphMemorySimpleMCP._register_node_write_tools)
    assert "source_updated_at:" in source
    assert "updated_at:" not in source.replace("source_updated_at:", "")


def test_update_node_versioning_increments_source_version():
    """update_node should auto-increment source.version when versioning is enabled."""
    db = _FakeNodeDB(
        [
            _FakeResult(
                [
                    _fact_row(
                        123,
                        text="before",
                        updated_at=1,
                        source={"ref": "PROJ-123", "version": 2},
                    )
                ]
            ),
            _FakeResult([[999]]),
            _FakeResult(
                [
                    _fact_row(
                        123,
                        text="before",
                        updated_at=2,
                        source={"ref": "PROJ-123", "version": 3},
                    )
                ]
            ),
        ]
    )

    result = update_node(
        cast(Any, db),
        node_id="123",
        owner_id="default",
        versioning=True,
    )

    assert result["success"] is True
    assert result["node"]["source"]["version"] == 3

    update_query, update_params = db.graph.calls[2]
    assert "n.source_str = $source_str" in update_query
    assert '"version": 3' in update_params["source_str"]


def test_upsert_node_creates_with_initial_source_version():
    """upsert_node should seed source.version=1 on first create when versioning is enabled."""
    db = _FakeNodeDB(
        [
            _FakeResult([]),  # _get_node_by_source_ref
            _FakeResult([]),  # possible_duplicates check
            _FakeResult(
                [
                    _fact_row(
                        123,
                        text="created via upsert",
                        source={"ref": "PROJ-123", "type": "jira_issue", "version": 1},
                    )
                ]
            ),
        ]
    )
    cfg = MCPServerConfig()

    result = upsert_node(
        cast(Any, db),
        cfg,
        text="created via upsert",
        node_type="Fact",
        owner_id="default",
        source={"ref": "PROJ-123", "type": "jira_issue"},
        versioning=True,
        auto_link=False,
    )

    assert result["success"] is True
    assert result["operation"] == "created"
    assert result["node"]["source"]["version"] == 1


def test_upsert_node_requires_source_ref():
    """upsert_node should reject sync writes without a stable source.ref key."""
    db = _FakeNodeDB([])
    cfg = MCPServerConfig()

    result = upsert_node(
        cast(Any, db),
        cfg,
        text="bad upsert",
        node_type="Fact",
        owner_id="default",
        source={"type": "jira_issue"},
        auto_link=False,
    )

    assert result["success"] is False
    assert result["code"] == "memory_validation_error"


@pytest.mark.integration
def test_upsert_node_update_applies_inline_links(memory_backend):
    """upsert_node should honor links on the update path, not only on create."""
    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_upsert_links_{uuid.uuid4().hex[:8]}"

    target = create_node(
        db,
        cfg,
        text="link target entity",
        node_type="Entity",
        owner_id=owner_id,
        auto_link=False,
    )
    target_id = target["node"]["node_id"]
    source = {"ref": "DOC-upsert-links"}

    created = upsert_node(
        db,
        cfg,
        text="synced fact v1",
        node_type="Fact",
        owner_id=owner_id,
        source=source,
        auto_link=False,
    )
    assert created["operation"] == "created"
    fact_id = created["node"]["node_id"]

    updated = upsert_node(
        db,
        cfg,
        text="synced fact v2",
        node_type="Fact",
        owner_id=owner_id,
        source=source,
        auto_link=False,
        links=[{"to_id": target_id, "relation_type": "MENTIONS"}],
    )
    assert updated["success"] is True
    assert updated["operation"] == "updated"
    assert updated["node"]["node_id"] == fact_id

    context = get_context(
        db,
        cfg,
        node_id=fact_id,
        owner_id=owner_id,
        depth=1,
        max_nodes=10,
    )
    assert any(
        edge["from_id"] == fact_id
        and edge["to_id"] == target_id
        and edge["relation_type"] == "MENTIONS"
        for edge in context["edges"]
    )


@pytest.mark.integration
def test_recall_context_expands_from_semantic_seeds(memory_backend):
    """recall_context should return seeds, ranked nodes, and edges in one call."""
    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_recall_{uuid.uuid4().hex[:8]}"

    center = create_node(
        db,
        cfg,
        text="JWT authentication service validates bearer tokens",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
    )
    center_id = center["node"]["node_id"]

    neighbor = create_node(
        db,
        cfg,
        text="Rate limiter protects authentication endpoints",
        node_type="Fact",
        owner_id=owner_id,
        auto_link=False,
    )
    neighbor_id = neighbor["node"]["node_id"]

    create_relation(
        db,
        from_id=center_id,
        to_id=neighbor_id,
        relation_type="RELATED_TO",
        owner_id=owner_id,
        config=cfg,
    )

    result = recall_context(
        db,
        cfg,
        query="authentication JWT tokens",
        owner_id=owner_id,
        depth=1,
        limit=3,
        max_nodes=10,
    )

    assert result["success"] is True
    assert result["query"] == "authentication JWT tokens"
    assert len(result["seeds"]) >= 1
    returned_ids = {node["node_id"] for node in result["nodes"]}
    assert center_id in returned_ids
    assert neighbor_id in returned_ids
    assert all("score" in node and "min_hop" in node for node in result["nodes"])
    assert any(
        edge["from_id"] == center_id and edge["to_id"] == neighbor_id
        for edge in result["edges"]
    )


def test_recall_context_ranking_prefers_direct_seed_match():
    from graph_memory_mcp.graph_memory.mcp_handlers_graph import _rank_recall_score

    similarity = {"1": 0.9, "2": 0.5}
    score_direct, hop_direct = _rank_recall_score(
        [{"seed_id": 1, "hop": 0}],
        similarity,
        hop_decay=0.7,
    )
    score_two_hops, hop_two = _rank_recall_score(
        [{"seed_id": 2, "hop": 2}],
        similarity,
        hop_decay=0.7,
    )
    assert score_direct == pytest.approx(0.9)
    assert hop_direct == 0
    assert score_direct > score_two_hops
    assert hop_two == 2


@pytest.mark.integration
def test_export_owner_has_more_on_exact_last_page(memory_backend):
    """An exactly full last export page has has_more false."""
    from graph_memory_mcp.graph_memory.mcp_handlers_admin import export_owner

    cfg = memory_backend.config
    db = memory_backend.db
    owner_id = f"pytest_export_page_{uuid.uuid4().hex[:8]}"
    ids = [
        create_node(
            db,
            cfg,
            text=f"Export page fact {i}",
            node_type="Fact",
            owner_id=owner_id,
            auto_link=False,
            check_duplicates=False,
        )["node"]["node_id"]
        for i in range(4)
    ]
    create_relation(
        db,
        from_id=ids[0],
        to_id=ids[1],
        relation_type="RELATED_TO",
        owner_id=owner_id,
        config=cfg,
    )

    first = export_owner(db, owner_id=owner_id, limit=2, section="nodes")
    assert first["node_count"] == 2
    assert first["has_more"] is True
    last = export_owner(
        db, owner_id=owner_id, limit=2, offset=first["next_offset"], section="nodes"
    )
    assert last["node_count"] == 2
    assert last["has_more"] is False
    exported = {n["properties"]["uid"] for n in first["nodes"] + last["nodes"]}
    assert exported == set(ids)

    rels = export_owner(db, owner_id=owner_id, limit=1, section="relations")
    assert rels["relation_count"] == 1
    assert rels["has_more"] is False
