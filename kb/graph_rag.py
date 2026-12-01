"""Part 6 — GraphRAG: answer by walking the knowledge graph, not by ranking chunks.

    seeds     entities/symbols named in the question  +  pages BM25 likes best
    expand    breadth-first walk up to `hops`, skipping structural edges and hub nodes
    textualize  typed facts  "head -[REL]-> tail  (source; evidence)"  + best chunk per reached page

Global/community summaries (Edge et al., 2024) are a stretch goal; this is the *local* variant.

    python -m kb.graph_rag "Can I use the 3D view together with map mode?"
    python -m kb.graph_rag --related "map mode"
"""
from __future__ import annotations

import argparse
import re
from collections import deque
from functools import lru_cache

from . import llm
from .flat_rag import generate
from .graph_build import canon, load
from .retriever import get_retriever, tokenize

SKIP_RELATIONS = {"IN_SECTION", "NEXT", "MEMBER_OF"}   # structural: they connect everything to everything
HUB_DEGREE = 40                                        # do not expand *through* nodes busier than this
MAX_FACTS = 40
MAX_PAGES = 6


@lru_cache(maxsize=1)
def graph():
    return load()


def _label(g, n: str) -> str:
    return g.nodes[n].get("label", n)


# --------------------------------------------------------------------------- seeds
def seeds(question: str, g=None, k_pages: int = 3) -> list[str]:
    """Return seed node ids for the question, most specific first, no duplicates:
      1. every Symbol / Entity node whose canonical label occurs in the question
         (match whole words; for single-word labels require length >= 4 to avoid noise),
      2. the pages of the top-`k_pages` BM25 chunks for the question ("page:<slug>").
    """
    g = g or graph()
    q_canon = canon(question)
    found = []

    # 1. Match entity/symbol labels in the question (longest first)
    candidates = []
    for n, d in g.nodes(data=True):
        if d.get("type") in ("Symbol", "Feature", "Method", "Option", "Event",
                              "Library", "Mode", "Component", "Value"):
            label = canon(d.get("label", ""))
            if label:
                candidates.append((label, n))

    # Sort by label length descending (match longest first)
    candidates.sort(key=lambda x: -len(x[0]))

    matched_spans = []
    for label, node in candidates:
        # Single-word labels must be >= 4 chars to avoid noise
        if " " not in label and len(label) < 4:
            continue
        # Whole word match
        pattern = r"\b" + re.escape(label) + r"\b"
        if re.search(pattern, q_canon):
            # Check no overlap with already matched spans
            m = re.search(pattern, q_canon)
            span = (m.start(), m.end())
            if not any(s <= span[0] < e or s < span[1] <= e for s, e in matched_spans):
                found.append(node)
                matched_spans.append(span)

    # 2. BM25 page seeds
    hits = get_retriever().search(question, k_pages)
    for h in hits:
        pid = f"page:{h['slug']}"
        if pid in g and pid not in found:
            found.append(pid)

    return list(dict.fromkeys(found))  # dedupe, preserve order


# --------------------------------------------------------------------------- expand
def expand(g, start: list[str], hops: int = 2) -> tuple[set[str], list[tuple]]:
    """Breadth-first walk from the seeds over edges in BOTH directions (g.out_edges and
    g.in_edges), up to `hops` steps. Ignore edges whose relation is in SKIP_RELATIONS.
    A node with total degree > HUB_DEGREE may be reached but is not expanded further
    (seeds are always expanded). Returns (visited nodes, list of traversed edges as
    (u, v, data) tuples, each edge once)."""
    # Part 6 — TODO: BFS over in+out edges with relation filter and hub cut-off
    visited = set()
    edge_list = []
    seen_edges = set()
    queue = deque()

    seed_set = set(start)
    for s in start:
        if s in g:
            visited.add(s)
            queue.append((s, 0))

    while queue:
        node, depth = queue.popleft()
        if depth >= hops:
            continue
        # Don't expand through hubs (unless it's a seed)
        if node not in seed_set and g.degree(node) > HUB_DEGREE:
            continue

        # Both directions
        all_edges = list(g.out_edges(node, data=True)) + list(g.in_edges(node, data=True))
        for u, v, d in all_edges:
            if d.get("relation") in SKIP_RELATIONS:
                continue
            edge_key = (u, v, id(d))
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            edge_list.append((u, v, d))

            neighbor = v if u == node else u
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append((neighbor, depth + 1))

    return visited, edge_list


# --------------------------------------------------------------------------- textualize
def _edge_score(d: dict, question_tokens: set[str], g, u, v) -> float:
    """Prefer semantic (llm) edges and edges whose endpoints share words with the question."""
    words = set(tokenize(_label(g, u) + " " + _label(g, v)))
    return {"llm": 3.0, "derived": 1.0}.get(d.get("layer"), 0.5) + len(words & question_tokens)


def textualize(g, question: str, nodes: set[str], edges: list[tuple]) -> tuple[str, list[str]]:
    """Turn the subgraph into LLM context. Returns (context text, page slugs used).

    * Facts: keep llm-layer and RELATED/LINKS_TO/MENTIONS edges, rank them with _edge_score,
      keep the top MAX_FACTS, one line each:
          Chart.layout -[REQUIRES]-> chart.load   [graph-nexus-api-chart-layout] "evidence..."
      (llm edges carry an evidence quote; other edges just the source slug).
    * Passages: for the reached pages (page:<slug> nodes), rank them by how many kept facts
      cite them, keep MAX_PAGES, and add the best BM25 chunk *from that page* for the question.
      Format passages as "[slug] text" so generate() can cite them.
    """
    # Part 6 — TODO: rank + format facts, then attach one passage per top page
    q_tokens = set(tokenize(question))

    # 1. Filter + rank facts
    keep_layers = {"llm"}
    keep_rels = {"RELATED", "LINKS_TO", "MENTIONS"}
    facts = []
    for u, v, d in edges:
        if d.get("layer") in keep_layers or d.get("relation") in keep_rels:
            score = _edge_score(d, q_tokens, g, u, v)
            facts.append((score, u, v, d))

    facts.sort(key=lambda x: -x[0])
    facts = facts[:MAX_FACTS]

    # Format fact lines
    fact_lines = []
    page_mentions = {}  # slug -> count
    for _, u, v, d in facts:
        src = d.get("source", "")
        ev = d.get("evidence", "")
        line = f"{_label(g, u)} -[{d['relation']}]-> {_label(g, v)}"
        if ev:
            line += f'  [{src}] "{ev}"'
        elif src:
            line += f"  [{src}]"
        fact_lines.append(line)
        # Count page mentions for ranking
        if src and not src.startswith("derived"):
            page_mentions[src] = page_mentions.get(src, 0) + 1

    # 2. Passages: top pages by fact citation count
    # Also add page nodes from the subgraph
    for n in nodes:
        if n.startswith("page:"):
            slug = n[5:]
            if slug not in page_mentions:
                page_mentions[slug] = 0

    top_pages = sorted(page_mentions, key=lambda s: -page_mentions[s])[:MAX_PAGES]

    # Best BM25 chunk from each page
    retriever = get_retriever()
    passages = []
    for slug in top_pages:
        # Search for question, filter to this page's chunks
        all_hits = retriever.search(question, 20)
        page_hits = [h for h in all_hits if h["slug"] == slug]
        if page_hits:
            passages.append(f"[{slug}] {page_hits[0]['text']}")
        else:
            passages.append(f"[{slug}]")

    text = "## Facts from knowledge graph\n" + "\n".join(fact_lines)
    if passages:
        text += "\n\n## Passages\n" + "\n\n".join(passages)

    return text, top_pages

# --------------------------------------------------------------------------- answer
def answer(question: str, hops: int = 2, hybrid: bool = False) -> dict:
    """GraphRAG answer. hybrid=True also appends the flat-RAG top-4 chunks (graph + text)."""
    g = graph()
    start = seeds(question, g)
    nodes, edges = expand(g, start, hops)
    context, pages = textualize(g, question, nodes, edges)
    if hybrid:
        extra = [c for c in get_retriever().search(question, 4) if c["slug"] not in pages]
        context += "\n\n" + "\n\n".join(f"[{c['slug']}] {c['text']}" for c in extra)
        pages += list(dict.fromkeys(c["slug"] for c in extra))
    return {"answer": generate(question, context), "pages": pages, "seeds": start[:10],
            "subgraph": {"nodes": len(nodes), "edges": len(edges)},
            "context_tokens": llm.approx_tokens(context)}


def related(entity: str, g=None) -> list[str]:
    """Every semantic (llm-layer) edge touching an entity, for exploration in class."""
    g = g or graph()
    key = canon(entity)
    nodes = [n for n, d in g.nodes(data=True) if canon(d.get("label", "")) == key]
    out = []
    for n in nodes:
        for u, v, d in list(g.out_edges(n, data=True)) + list(g.in_edges(n, data=True)):
            if d.get("layer") == "llm":
                out.append(f"{_label(g, u)} -[{d['relation']}]-> {_label(g, v)}  [{d['source']}]")
    return sorted(set(out))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--related")
    ap.add_argument("--hybrid", action="store_true")
    args = ap.parse_args()
    if args.related:
        print("\n".join(related(args.related)) or "(no semantic edges: did you build with the LLM layer?)")
    else:
        q = " ".join(args.question) or "Can I use the 3D view together with map mode?"
        out = answer(q, hybrid=args.hybrid)
        print(out["answer"], "\n\npages:", ", ".join(out["pages"]))
        print("seeds:", out["seeds"], "| subgraph:", out["subgraph"])
