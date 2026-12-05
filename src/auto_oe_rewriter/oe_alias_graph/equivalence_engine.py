"""Union-Find transitive OE equivalence closure and canonical representative engine (TRAP-22)."""

from __future__ import annotations

from collections import deque
from datetime import date

from auto_oe_rewriter.oe_alias_graph.contracts import (
    AliasEdgeSpec,
    AliasResolutionResult,
    EquivalenceCluster,
    OeNodeSpec,
    OeTier,
    TIER_RANK_ORDER,
)


def _parse_revision_ordinal(raw_date: str) -> int:
    try:
        return date.fromisoformat(raw_date[:10]).toordinal()
    except ValueError:
        return 0


def canonical_sort_key(node: OeNodeSpec) -> tuple[int, int, int, str]:
    """Order-independent canonical comparator (TRAP-22).

    Lower tuple wins:
    1. Higher authority tier (OEM_CURRENT < OES < AFTERMARKET < LEGACY < UNKNOWN)
    2. Newer revision date (-ordinal)
    3. Shorter OE code length
    4. Lexicographic OE code tie-breaker
    """
    return (
        TIER_RANK_ORDER.get(node.tier, 99),
        -_parse_revision_ordinal(node.revision_date),
        len(node.oe_code),
        node.oe_code,
    )


class _DisjointSet:
    """Path-compressed Union-Find with deterministic lexical union rule."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def add(self, item: str) -> None:
        if item not in self._parent:
            self._parent[item] = item

    def find(self, item: str) -> str:
        self.add(item)
        root = item
        while self._parent[root] != root:
            root = self._parent[root]
        curr = item
        while self._parent[curr] != root:
            nxt = self._parent[curr]
            self._parent[curr] = root
            curr = nxt
        return root

    def union(self, left: str, right: str) -> None:
        r_left = self.find(left)
        r_right = self.find(right)
        if r_left == r_right:
            return
        if r_left < r_right:
            self._parent[r_right] = r_left
        else:
            self._parent[r_left] = r_right

    def groups(self) -> dict[str, list[str]]:
        grouped: dict[str, list[str]] = {}
        for item in sorted(self._parent):
            root = self.find(item)
            grouped.setdefault(root, []).append(item)
        return grouped


class OeEquivalenceEngine:
    """Builds deterministic transitive equivalence classes from OE nodes and synonym edges."""

    def __init__(
        self,
        *,
        epoch_id: str,
        epoch_fingerprint: str,
        nodes: tuple[OeNodeSpec, ...],
        edges: tuple[AliasEdgeSpec, ...],
    ) -> None:
        self.epoch_id = epoch_id
        self.epoch_fingerprint = epoch_fingerprint
        self._nodes: dict[str, OeNodeSpec] = {}
        self._adjacency: dict[str, set[str]] = {}
        self._directed_supersession: dict[str, set[str]] = {}
        self._clusters_by_id: dict[str, EquivalenceCluster] = {}
        self._member_to_cluster: dict[str, str] = {}
        self._build_graph(nodes, edges)

    def _register_node(self, node: OeNodeSpec) -> None:
        existing = self._nodes.get(node.oe_code)
        if existing is None or canonical_sort_key(node) < canonical_sort_key(existing):
            self._nodes[node.oe_code] = node
        self._adjacency.setdefault(node.oe_code, set())

    def _detect_directed_cycle(self, members: list[str]) -> bool:
        color: dict[str, int] = {m: 0 for m in members}
        member_set = set(members)

        def dfs(curr: str) -> bool:
            color[curr] = 1
            for nxt in sorted(self._directed_supersession.get(curr, ())):
                if nxt not in member_set:
                    continue
                if color[nxt] == 1:
                    return True
                if color[nxt] == 0 and dfs(nxt):
                    return True
            color[curr] = 2
            return False

        for code in members:
            if color[code] == 0 and dfs(code):
                return True
        return False

    def _build_supersession_chain(self, members: list[str], canonical_oe: str) -> tuple[str, ...]:
        """Build cycle-safe topological/distance-ordered supersession path ending at canonical_oe."""
        member_set = set(members)
        reverse_adj: dict[str, list[str]] = {m: [] for m in members}
        for src in members:
            for dst in sorted(self._directed_supersession.get(src, ())):
                if dst in member_set and src != dst:
                    reverse_adj[dst].append(src)
        visited: list[str] = [canonical_oe]
        seen = {canonical_oe}
        queue: deque[str] = deque([canonical_oe])
        while queue:
            curr = queue.popleft()
            for prev in sorted(reverse_adj.get(curr, ())):
                if prev not in seen:
                    seen.add(prev)
                    visited.append(prev)
                    queue.append(prev)
        visited.reverse()
        return tuple(visited)

    def _build_graph(self, nodes: tuple[OeNodeSpec, ...], edges: tuple[AliasEdgeSpec, ...]) -> None:
        dsu = _DisjointSet()
        for node in nodes:
            if node.oe_code:
                self._register_node(node)
                dsu.add(node.oe_code)

        # Normalize edge list deterministically so input order never affects graph state (TRAP-22).
        sorted_edges = sorted(
            edges,
            key=lambda e: (e.source_oe, e.target_oe, e.relation, round(e.confidence, 6)),
        )
        edge_weights: list[tuple[str, str, float]] = []
        for edge in sorted_edges:
            if not edge.source_oe or not edge.target_oe:
                continue
            for endpoint in (edge.source_oe, edge.target_oe):
                if endpoint not in self._nodes:
                    self._register_node(
                        OeNodeSpec(
                            oe_code=endpoint,
                            tier=OeTier.UNKNOWN,
                            revision_date="1970-01-01",
                            part_category="UNKNOWN",
                        )
                    )
                dsu.add(endpoint)
            dsu.union(edge.source_oe, edge.target_oe)
            self._adjacency.setdefault(edge.source_oe, set()).add(edge.target_oe)
            self._adjacency.setdefault(edge.target_oe, set()).add(edge.source_oe)
            if edge.relation == "SUPERSEDED_BY":
                self._directed_supersession.setdefault(edge.source_oe, set()).add(edge.target_oe)
            edge_weights.append((edge.source_oe, edge.target_oe, edge.confidence))

        for _, members in sorted(dsu.groups().items()):
            member_nodes = [self._nodes[code] for code in members]
            canonical_node = min(member_nodes, key=canonical_sort_key)
            canonical_oe = canonical_node.oe_code
            cluster_id = f"CLU-{canonical_oe}"
            member_set = set(members)
            confs = [w for s, t, w in edge_weights if s in member_set and t in member_set]
            avg_conf = round(sum(confs) / len(confs), 4) if confs else 1.0
            categories = [n.part_category for n in member_nodes if n.part_category != "UNKNOWN"]
            part_category = canonical_node.part_category if canonical_node.part_category != "UNKNOWN" else (
                sorted(categories)[0] if categories else "UNKNOWN"
            )
            has_cycle = self._detect_directed_cycle(members)
            chain = self._build_supersession_chain(members, canonical_oe)
            cluster = EquivalenceCluster(
                cluster_id=cluster_id,
                canonical_oe=canonical_oe,
                members=tuple(sorted(members)),
                part_category=part_category,
                avg_edge_confidence=avg_conf,
                has_cycle=has_cycle,
                supersession_chain=chain,
            )
            self._clusters_by_id[cluster_id] = cluster
            for code in members:
                self._member_to_cluster[code] = cluster_id

    def _shortest_hop_distance(self, start_oe: str, target_oe: str) -> int:
        if start_oe == target_oe:
            return 0
        seen = {start_oe}
        queue: deque[tuple[str, int]] = deque([(start_oe, 0)])
        while queue:
            curr, dist = queue.popleft()
            for nxt in sorted(self._adjacency.get(curr, ())):
                if nxt == target_oe:
                    return dist + 1
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append((nxt, dist + 1))
        return -1

    def resolve_oe(self, raw_oe_code: str) -> AliasResolutionResult:
        """Resolve any OE code to its deterministic canonical OE representative and sibling aliases."""
        normalized = raw_oe_code.strip().upper().replace("-", "")
        cluster_id = self._member_to_cluster.get(normalized)
        if cluster_id is None:
            return AliasResolutionResult(
                queried_oe=normalized,
                canonical_oe=normalized,
                cluster_id=None,
                synonyms=(normalized,) if normalized else (),
                part_category="UNKNOWN",
                resolved=False,
                hop_distance=0,
                epoch_id=self.epoch_id,
                epoch_fingerprint=self.epoch_fingerprint,
            )
        cluster = self._clusters_by_id[cluster_id]
        hops = self._shortest_hop_distance(normalized, cluster.canonical_oe)
        return AliasResolutionResult(
            queried_oe=normalized,
            canonical_oe=cluster.canonical_oe,
            cluster_id=cluster.cluster_id,
            synonyms=cluster.members,
            part_category=cluster.part_category,
            resolved=True,
            hop_distance=max(0, hops),
            epoch_id=self.epoch_id,
            epoch_fingerprint=self.epoch_fingerprint,
        )

    def list_clusters(self) -> tuple[EquivalenceCluster, ...]:
        return tuple(self._clusters_by_id[cid] for cid in sorted(self._clusters_by_id))

    def clusters_for_category(self, part_category: str) -> tuple[EquivalenceCluster, ...]:
        cat = part_category.strip().upper()
        return tuple(
            cluster
            for cluster in self.list_clusters()
            if cluster.part_category == cat
        )
