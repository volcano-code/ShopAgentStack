"""Published-snapshot contract simulator. No live service or answer publication."""
from scripts.m44_graph import PolicyGraph, snapshot
from shop_agent_stack.knowledge import eligible


class PublishedGraph:
    """Use current candidates for a stale graph. Never reuse a stale non-graph index either.

    read() supplies (authoritative epoch, documents) for the current request.
    rank_current(query, active_docs, graph_neighbors_or_none) owns the single
    retrieval path. Its ids still need downstream Java evidence verification.
    """
    def __init__(self, docs, at, epoch):
        self.epoch = epoch
        self.graph = PolicyGraph(docs, at)

    def rank(self, query, at, read, rank_current):
        try:
            epoch, docs = read()
            before = snapshot(docs, at, False)
            if not before:
                return []
            active = [d for d in docs if eligible(d, at, False)]
            neighbors = self.graph.expand(query, active, at) if self.epoch == epoch else None
            ranked = list(rank_current(query, active, neighbors))
            current_epoch, current = read()
            if epoch != current_epoch or before != snapshot(current, at, False):
                return []
            allowed = {entry[0] for entry in before}
            return list(dict.fromkeys(k for k in ranked[:20] if k in allowed))[:5]
        except (ValueError, TypeError, KeyError, OSError):
            return []
