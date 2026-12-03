from __future__ import annotations
from collections import Counter, defaultdict
from itertools import combinations

import networkx as nx


"""Class cốt lõi"""
class PartitionScheme():
    def __init__(self, heat_graph: nx.Graph, partitions: dict[int, set[int]]):
        self.heat_graph = heat_graph
        self.partitions = partitions
        """
        partitions = {
            1: {0, 1, 2},  # Máy A chứa đỉnh 0, 1, 2
            2: {3, 4}      # Máy B chứa đỉnh 3, 4
        }
        """


class CreatePartitionScheme():
    """Mỗi op là một lần truy cập với table, tuple_id và attrs.

    tuple_id là khóa chính hoặc danh sách/tuple giá trị theo thứ tự khóa ghép.
    Op kiểu cũ thiếu table được hiểu là truy cập bảng customers.
    """

    def __init__(self, transactions: list[dict]):
        self.transactions = transactions
        self.heat_graph: nx.Graph | None = None

    def build_heat_graph(self) -> nx.Graph:
        access_counts = Counter()
        co_access_counts = Counter()
        for tx in self.transactions:
            projections = set()
            for op in tx['ops']:
                row_key = op['tuple_id']
                if isinstance(row_key, list):
                    row_key = tuple(row_key)
                projection = (op.get('table', 'customers'), row_key, tuple(sorted(set(op['attrs']))))
                access_counts[projection] += 1
                projections.add(projection)

            for left, right in combinations(sorted(projections), 2):
                if left[:2] != right[:2]:
                    co_access_counts[left, right] += 1

        heat_graph = nx.Graph()
        node_ids = {}
        row_nodes = defaultdict(list)
        for node_id, projection in enumerate(sorted(access_counts), start=1):
            table, row_key, attrs = projection
            node_ids[projection] = node_id
            row_nodes[table, row_key].append(node_id)
            heat_graph.add_node(node_id, table=table, tuple_id=row_key,
                                attrs=list(attrs), weight=float(access_counts[projection]))

        for (left, right), weight in co_access_counts.items():
            heat_graph.add_edge(node_ids[left], node_ids[right], weight=float(weight))

        # Cạnh 0 nối các projection của cùng dòng để bước coarsening nhận diện chúng.
        for nodes in row_nodes.values():
            for u, v in combinations(nodes, 2):
                heat_graph.add_edge(u, v, weight=0.0)

        self.heat_graph = heat_graph
        return heat_graph

    def run(self) -> PartitionScheme:
        graph = self.build_heat_graph()
        initial_partitions = {0: set(graph.nodes())}
        return PartitionScheme(graph, initial_partitions)
