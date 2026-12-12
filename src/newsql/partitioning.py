from __future__ import annotations
import copy
from functools import lru_cache
from itertools import combinations, islice
import networkx as nx
try:
    from .partition_scheme import PartitionScheme
    from ..BPG.bpg import bpg_partition
except ImportError:
    from newsql.partition_scheme import PartitionScheme
    from BPG.bpg import bpg_partition


def _neighborhood_groups(heat_graph: nx.Graph, vertex: int, depth: int) -> list[list[list[int]]]:
    """
    Liệt kê các nhóm đỉnh ứng viên quanh vertex theo từng mức hop (mục 5.4.1, β mặc định = 2).
    Trả về [nhóm 0 hop, nhóm 1 hop, nhóm 2 hop]:
        - 0 hop: [vertex]
        - 1 hop: [vertex, n] với n kề vertex
        - 2 hop: [vertex, n, nn] với nn kề n, cách vertex đúng 2 cạnh
    Thứ tự duyệt theo thứ tự kề của networkx nên kết quả ổn định giữa các lần chạy.
    """
    levels: list[list[list[int]]] = [[[vertex]]]
    if depth < 1 or vertex not in heat_graph:
        return levels
    one_hop = [n for n in dict.fromkeys(heat_graph.neighbors(vertex)) if n != vertex]
    levels.append([[vertex, n] for n in one_hop])
    if depth >= 2:
        one_hop_set = set(one_hop)
        two_hops: list[list[int]] = []
        seen: set[tuple[int, int]] = set()
        for n in one_hop:
            for nn in heat_graph.neighbors(n):
                if nn != vertex and nn not in one_hop_set and (n, nn) not in seen:
                    seen.add((n, nn))
                    two_hops.append([vertex, n, nn])
        levels.append(two_hops)
    return levels


def _cut_weight(heat_graph: nx.Graph, partitions: dict[int, set[int]]) -> float:
    """Tổng trọng số cạnh (weight > 0) mà hai đầu không có partition lưu chung (tính cả bản sao)."""
    owners: dict[int, set[int]] = {}
    for pid, vertices in partitions.items():
        for v in vertices:
            owners.setdefault(v, set()).add(pid)
    total = 0.0
    for u, v, data in heat_graph.edges(data=True):
        w = float(data.get("weight", 0.0))
        if w > 0 and not (owners.get(u, set()) & owners.get(v, set())):
            total += w
    return total


def _cut_delta(graph, partitions, origin, target, *, replicate=False):
    """Tính phần đổi của lát cắt từ các cạnh chạm nhóm đỉnh được chuyển."""
    bits = {site: 1 << i for i, site in enumerate(partitions)}
    masks = dict.fromkeys(graph, 0)
    for site, vertices in partitions.items():
        for vertex in vertices:
            masks[vertex] |= bits[site]
    removed = 0 if replicate else bits[origin]
    changed = {vertex: (mask & ~removed) | bits[target] for vertex, mask in masks.items()}

    @lru_cache(None)
    def individual(vertex):
        return sum(
            max(0, data.get("weight", 0.0)) *
            (bool(masks[vertex] & masks[other]) - bool(changed[vertex] & masks[other]))
            for other, data in graph[vertex].items() if vertex != other
        )

    def group(vertices):
        delta = sum(individual(vertex) for vertex in vertices)
        for left, right in combinations(vertices, 2):
            weight = (graph.get_edge_data(left, right) or {}).get("weight", 0.0)
            if weight > 0:
                delta += weight * (bool(changed[left] & masks[right]) + bool(masks[left] & changed[right])
                                   - bool(masks[left] & masks[right]) - bool(changed[left] & changed[right]))
        return delta

    return group


class FirstPartitioning(): # Algorithm 5
    def __init__(self, partition_scheme: PartitionScheme, site_num: int):
        self.partition_scheme = partition_scheme
        self.heat_graph = partition_scheme.heat_graph
        self.site_num = site_num

    # coarsening graph: Gom cụm các đỉnh projection nối nhau bằng cạnh trọng số 0 (thuộc cùng một tuple) thành một đỉnh đại diện với tổng trọng số nhiệt
    # gom cụm các đỉnh thành 1 tập duy nhất, lúc này chỉ cần quản lí theo từng tập, nhiệt của mỗi tập mới bằng tổng nhiệt của các đỉnh cộng lại
    def _coarsening_graph(self) -> tuple[nx.Graph, dict[int, list[int]], dict[int, int]]:
        zero_graph = nx.Graph()
        zero_graph.add_nodes_from(self.heat_graph.nodes(data=True))
        for u, v, d in self.heat_graph.edges(data=True):
            if float(d.get('weight', 0.0)) == 0.0:
                zero_graph.add_edge(u, v)

        coarse_g = nx.Graph()
        node_to_coarse: dict[int, int] = {}
        coarse_to_nodes: dict[int, list[int]] = {}

        for c_idx, comp in enumerate(nx.connected_components(zero_graph)):
            members = list(comp)
            coarse_to_nodes[c_idx] = members
            total_w = sum(float(self.heat_graph.nodes[n].get('weight', 1.0)) for n in members)
            coarse_g.add_node(c_idx, weight=total_w)
            for n in members:
                node_to_coarse[n] = c_idx

        for u, v, d in self.heat_graph.edges(data=True):
            w = float(d.get('weight', 0.0))
            if w > 0.0:
                cu, cv = node_to_coarse[u], node_to_coarse[v]
                if cu != cv:
                    cur_w = float(coarse_g.get_edge_data(cu, cv, {}).get('weight', 0.0))
                    coarse_g.add_edge(cu, cv, weight=cur_w + w)

        return coarse_g, coarse_to_nodes, node_to_coarse

    def run(self) -> PartitionScheme:
        if not isinstance(self.site_num, int) or isinstance(self.site_num, bool) or self.site_num <= 0:
            raise ValueError('site_num phai la so nguyen duong')
        coarse_g, coarse_to_nodes, _ = self._coarsening_graph()

        partitions: dict[int, set[int]] = {p: set() for p in range(self.site_num)}
        partition_loads: dict[int, float] = {p: 0.0 for p in range(self.site_num)}
        visited: set[int] = set()

        sorted_nodes = sorted(
            coarse_g.nodes(),
            key=lambda n: (float(coarse_g.nodes[n].get('weight', 1.0)), -n),
            reverse=True
        )

        # Hottest Tuples Seed: Phân bổ lần lượt các đỉnh nóng nhất vào từng partition ban đầu
        # tìm ra các đỉnh nóng nhất, chia đều cho các site, tránh tình trạng 1 site quá tải
        for p in range(min(self.site_num, len(sorted_nodes))):
            node = sorted_nodes[p]
            partitions[p].add(node)
            partition_loads[p] += float(coarse_g.nodes[node].get('weight', 1.0))
            visited.add(node)

        # Remaining Tuples Allocation: Lần lượt duyệt các đỉnh còn lại theo độ nóng giảm dần, chọn partition tối ưu dựa trên tổng trọng số cạnh kết nối và mức độ cân bằng tải
        # Ưu tiên xếp đỉnh vào partition có lực liên kết mạnh nhất để tránh việc transaction bị phân tán giữa các partition
        # Nếu không có liên kết hoặc độ liên kết bằng nhau, thuật toán sẽ chọn partition đang có tổng tải thấp nhất để đảm bảo cân bằng tải theo Equation 1
        for node in sorted_nodes:
            if node in visited:
                continue
            node_w = float(coarse_g.nodes[node].get('weight', 1.0))
            best_p = 0
            best_score = None
            for p in range(self.site_num):
                aff = sum(
                    float(coarse_g[node][nbr].get('weight', 0.0))
                    for nbr in coarse_g.neighbors(node)
                    if nbr in partitions[p]
                )
                score = (aff, -partition_loads[p])
                if best_score is None or score > best_score:
                    best_score = score
                    best_p = p
            partitions[best_p].add(node)
            partition_loads[best_p] += node_w
            visited.add(node)

        # UncoarseningGraph: Bung các đỉnh gom cụm về lại các đỉnh ban đầu trong đồ thị nhiệt
        # và gán nhãn partition tương ứng vào self.partition_scheme.partitions
        final_partitions: dict[int, set[int]] = {p: set() for p in range(self.site_num)}
        for p, c_nodes in partitions.items():
            for cn in c_nodes:
                for orig_node in coarse_to_nodes[cn]:
                    final_partitions[p].add(orig_node)
                    self.heat_graph.nodes[orig_node]['partition'] = p

        self.partition_scheme.partitions = final_partitions
        return self.partition_scheme


class PartitioningUnbalancedGraph(): # Algorithm 3
    def __init__(self, partition_scheme: PartitionScheme, site_num: int, workload_factor: float, hops: int = 2,
                 max_moves: int | None = None):
        self.partition_scheme = partition_scheme
        self.site_num = site_num
        self.workload_factor = workload_factor
        self.hops = hops # số hop tối đa khi xét di chuyển kèm hàng xóm (mặc định 2 theo bài báo)
        self.max_moves = max_moves

    def getLoads(self, partition_scheme: PartitionScheme) -> dict[int, float]:
        return {
            pid: sum(
                partition_scheme.heat_graph.nodes[v]["weight"]
                for v in vertices
            )
            for pid, vertices in partition_scheme.partitions.items()
        }

    def mostProeminentTuple(self, partition_scheme: PartitionScheme, overloadedPartition: int):
        """
        Tiêu chí vertex:
            - weight cao nhất
            - weighted degree thấp nhất

        Chọn ra các partition có workload lớn nhất nhưng số kết nối
        cạnh của nó nhỏ nhất. Đỡ tốn chi phí di chuyển.
        """

        graph = partition_scheme.heat_graph
        vertices = partition_scheme.partitions[overloadedPartition]

        candidate = None
        maxWeight = -1
        minDegree = float("inf")

        for v in vertices:
            weight = graph.nodes[v]["weight"]
            degree = graph.degree(v, weight="weight")

            if weight > maxWeight or (weight == maxWeight and degree < minDegree):
                candidate = v
                maxWeight = weight
                minDegree = degree

        # key
        return candidate

    def relocateTuple(self, partition_scheme: PartitionScheme, proeminent_tuple: int, underloadPartition: int, overloadPartition: int):
        """
        Thực hiện các bước sau (mục 5.4.1):
            Chuyển proeminent_tuple sang underloadPartition.
            Xét di chuyển kèm hàng xóm lân cận (cả nhóm), giới hạn self.hops bước nhảy (mặc định 2).
            Ưu tiên nhóm có tổng độ lệch ngoài ngưỡng nhỏ nhất. Tải đích không được vượt ngưỡng.
            Tải nguồn có thể tạm xuống dưới ngưỡng nếu bước chuyển giảm tổng độ lệch.
            Khi hòa độ lệch, ưu tiên cut nhỏ hơn rồi đến nhóm ít đỉnh hơn.

        Chỉ hàng xóm đang nằm cùng partition quá tải mới được kéo theo.
        Trả về True nếu đã di chuyển, False nếu không có nhóm hợp lệ (không sửa partition_scheme).
        """
        graph = partition_scheme.heat_graph
        partitions = partition_scheme.partitions
        source = partitions[overloadPartition]
        target = partitions[underloadPartition]
        if proeminent_tuple not in source or overloadPartition == underloadPartition:
            return False

        loads = self.getLoads(partition_scheme)
        total_heat = sum(graph.nodes[v]["weight"] for v in graph.nodes)
        avgWorkload = total_heat / len(partitions)
        minLoad = (1 - self.workload_factor) * avgWorkload
        maxLoad = (1 + self.workload_factor) * avgWorkload

        def imbalance(load: float) -> float:
            return max(minLoad - load, load - maxLoad, 0)

        source_load = loads[overloadPartition]
        target_load = loads[underloadPartition]
        current_imbalance = imbalance(source_load) + imbalance(target_load)
        best_key = None
        best_group: list[int] = []
        cut_delta = _cut_delta(graph, partitions, overloadPartition, underloadPartition)
        for level in _neighborhood_groups(graph, proeminent_tuple, self.hops):
            for group in level:
                group = list(dict.fromkeys(group))
                if not set(group).issubset(source):
                    continue
                removed = sum(graph.nodes[v]["weight"] for v in group)
                added = sum(graph.nodes[v]["weight"] for v in group if v not in target)
                new_source_load = source_load - removed
                new_target_load = target_load + added
                if new_target_load > maxLoad:
                    continue
                new_imbalance = imbalance(new_source_load) + imbalance(new_target_load)
                if new_source_load < minLoad and new_imbalance >= current_imbalance:
                    continue
                key = (new_imbalance, cut_delta(group), len(group))
                if best_key is None or key < best_key:
                    best_key = key
                    best_group = group

        if best_key is None:
            return False

        # Chuyển proeminent_tuple (và nhóm hàng xóm được chọn) sang underloadPartition.
        source.difference_update(best_group)
        target.update(best_group)
        return True

    def run(self, recursion_depth: int = 20) -> PartitionScheme:
        G = copy.deepcopy(self.partition_scheme)

        if recursion_depth == 0 or not G.partitions:
            return G

        loads = self.getLoads(G)
        # Partition có tổng workload thấp nhất
        underloadedPartition = min(loads, key=lambda pid: (loads[pid], pid))
        # Partition có tổng workload cao nhất
        overloadedPartition = max(loads, key=lambda pid: (loads[pid], -pid))
        avgWorkload = sum(loads.values()) / len(G.partitions)

        moves = 0
        while loads[overloadedPartition] > (1 + self.workload_factor) * avgWorkload:
            """
            Chọn một vertex phù hợp để di chuyển từ partition có workload cao
            nhất sang thấp nhất.
            """
            if self.max_moves is not None and moves >= self.max_moves:
                return G
            n = self.mostProeminentTuple(G, overloadedPartition)
            if n is None:
                break

            relocate_bool = self.relocateTuple(G, n, underloadedPartition, overloadedPartition)
            if not relocate_bool:
                break
            moves += 1

            loads = self.getLoads(G)
            underloadedPartition = min(loads, key=lambda pid: (loads[pid], pid))
            overloadedPartition = max(loads, key=lambda pid: (loads[pid], -pid))
            avgWorkload = sum(loads.values()) / len(G.partitions)

        loads = self.getLoads(G)
        # Key
        underloadedPartition = min(loads, key=lambda pid: (loads[pid], pid))
        overloadedPartition = max(loads, key=lambda pid: (loads[pid], -pid))

        if self.max_moves is None and (loads[overloadedPartition] > (1 + self.workload_factor) * avgWorkload or loads[underloadedPartition] < (1-self.workload_factor) * avgWorkload):
            G = PartitioningUnbalancedGraph(G, self.site_num, self.workload_factor, self.hops).run(recursion_depth=recursion_depth-1)

        return G

class PartitioningMinimumCutGraph(): # Algorithm 4
    """
    Giảm giao dịch phân tán.
    """
    def __init__(self, partition_scheme: PartitionScheme, workload_factor: float, depth_search: int = 2,
                 max_edges: int | None = None):
        self.partition_scheme = partition_scheme
        self.workload_factor = workload_factor
        self.depth_search = depth_search
        self.max_edges = max_edges

    def criticalEdges(self, partition_scheme: PartitionScheme) -> list[tuple[int, int, float]]:
        """
        Trả về danh sách các cạnh nối giữa hai partition khác nhau.
        return (u, v, weight)
        VD: critical_edges = [
                (1, 5, 10),
                (2, 6, 7),
                (3, 8, 4)
            ]
        """
        vertex_partitions = {}

        for pid, vertices in partition_scheme.partitions.items():
            for vertex in vertices:
                if vertex not in vertex_partitions:
                    vertex_partitions[vertex] = set()

                vertex_partitions[vertex].add(pid)

        critical_edges = []

        for u, v, data in partition_scheme.heat_graph.edges(data=True):
            weight = float(data["weight"])
            if weight <= 0:
                continue
            common_partitions = vertex_partitions[u] & vertex_partitions[v]

            if not common_partitions:
                critical_edges.append((u, v, weight))

        return critical_edges

    def hottestEdge(self, criticalEdges: list[tuple[int, int, float]]) -> tuple[int, int, float]:
        """Chỉ trả về một cạnh có weight lớn nhất duy nhất."""
        return max(criticalEdges, key=lambda edge: edge[2]) # (u, v, w) -> trả cạnh có w lớn nhất

    def migrateTuple(self, partition_scheme: PartitionScheme, vertices: list[int], origin_partition: int, target_partition: int) -> PartitionScheme:
        for vertex in vertices:
            partition_scheme.partitions[origin_partition].remove(vertex)
            partition_scheme.partitions[target_partition].add(vertex)
        return partition_scheme

    def checkBalance(self, partition_scheme: PartitionScheme) -> bool:
        """
        Kiểm tra Equation 1:
        load(partition) <= (1 + alpha) * average_load
        với mọi partition.
        """
        graph = partition_scheme.heat_graph
        partitions = partition_scheme.partitions
        k = len(partitions)

        if k == 0:
            return False

        # Tổng tải của tất cả đỉnh trong đồ thị
        total_load = sum(
            graph.nodes[v]["weight"]
            for v in graph.nodes
        )

        average_load = total_load / k
        upper_bound = (1 + self.workload_factor) * average_load

        for vertices in partitions.values():
            partition_load = sum(
                graph.nodes[v]["weight"]
                for v in vertices
            )

            if partition_load > upper_bound:
                return False

        return True

    def calculateMinimumCut(self, partition_scheme: PartitionScheme) -> float:
        """Trả về tổng trọng số các cạnh nối giữa các partition."""
        return _cut_weight(partition_scheme.heat_graph, partition_scheme.partitions)

    def updateMinCut(self, partition_scheme: PartitionScheme, vertex_groups, origin_partition: int, target_partition: int):
        """
        Trả về:
            minimal_cut -> float: tổng trọng số các cạnh nối giữa những partition khác nhau, nhỏ nhất.
            best_vertices -> list[int]: danh sách các đỉnh có cut nhỏ nhất.
        """
        minimal_cut = float("inf")
        best_vertices = []
        source_vertices = partition_scheme.partitions[origin_partition]
        partitions = partition_scheme.partitions
        target_vertices = partitions[target_partition]
        graph = partition_scheme.heat_graph
        loads = {site: sum(graph.nodes[v]["weight"] for v in members) for site, members in partitions.items()}
        limit = (1 + self.workload_factor) * sum(data["weight"] for _, data in graph.nodes(data=True)) / len(partitions)
        baseline = self.calculateMinimumCut(partition_scheme)
        delta = _cut_delta(graph, partitions, origin_partition, target_partition)
        for vertices in vertex_groups:
            vertices = list(vertices)
            if not set(vertices).issubset(source_vertices):
                continue
            source_load = loads[origin_partition] - sum(graph.nodes[v]["weight"] for v in vertices)
            target_load = loads[target_partition] + sum(graph.nodes[v]["weight"] for v in vertices if v not in target_vertices)
            if max(source_load, target_load) > limit or any(
                load > limit for site, load in loads.items() if site not in (origin_partition, target_partition)
            ):
                continue
            cut = baseline + delta(vertices)
            if cut < minimal_cut:
                minimal_cut = cut
                best_vertices = vertices

        return minimal_cut, best_vertices

    def explorePossibility(self, partition_scheme: PartitionScheme, vertex: int, origin_partition: int, target_partition: int):
        """
        Đầu vào:
            vertex: ID đỉnh cần chuyển.
            target_partition: ID partition đích.

        Đầu ra:
            Cạnh nhỏ nhất sau khi di chuyển đỉnh.

        Các bước làm:
            Di chuyển thử vertex vào target partition (tối đa 2 hops).
            Kiểm tra có vi phạm phương trình 1 (Kiểm soát cân bằng tải giữa partition).
            Tính cạnh nhỏ nhất.
            Lặp lại đến khi tìm được cạnh nhỏ nhất.

        Note:
            Chúng ta phải xét cả neighbor cách 1 cạnh và 2 cạnh.
                one_hop = set()
                    Tính min
                two_hop = set()
                    Tính min

            Code sẽ lặp lại 1 chút cho dễ debug chứ giờ nhiều hàm quá r.
        """

        current_cut = self.calculateMinimumCut(partition_scheme)
        minimal_cut = float('inf') # Cạnh nhỏ nhất sau khi di chuyển vertex.
        best_vertices = []
        source_vertices = partition_scheme.partitions[origin_partition]
        # Kiểm tra xem các đỉnh đều thuộc original partition hay không.
        if vertex not in source_vertices or origin_partition == target_partition:
            return -1, []
        # Mức 0 hop: chỉ vertex; 1 hop: vertex + 1 hàng xóm; 2 hop: vertex + đường đi 2 cạnh.
        for groups in _neighborhood_groups(partition_scheme.heat_graph, vertex, self.depth_search):
            cut, vertices = self.updateMinCut(partition_scheme, groups, origin_partition, target_partition)
            if cut < minimal_cut:
                minimal_cut = cut
                best_vertices = vertices
        # Nếu ko có trường hợp nào hợp lệ thì trả về -1
        if minimal_cut == float("inf") or minimal_cut >= current_cut:
            return -1, []
        return minimal_cut, best_vertices

    def checkMinPartition(self, original_scheme: PartitionScheme, new_scheme: PartitionScheme) -> bool:
        """Kiểm tra phương án mới có giảm tổng trọng số cạnh cắt không. (đây là equation 2)"""
        original_cut = self.calculateMinimumCut(original_scheme)
        new_cut = self.calculateMinimumCut(new_scheme)
        return new_cut < original_cut

    def createReplication(self, partition_scheme: PartitionScheme, vertex: int, target_partition: int):
        """Thêm vertex vào partition đích, giữ nguyên bản gốc."""
        partition_scheme.partitions[target_partition].add(vertex)
        return partition_scheme

    def explorePossibilititesReplication(self, partition_scheme: PartitionScheme, vertex_one: int, vertex_two: int, partition_one: int, partition_two: int) -> PartitionScheme:
        """
        Tạo bản sao dữ liệu nếu hàm explorePossibility không hợp lệ (trả về -1).
        Theo mục 5.4.1: nhân bản một đầu mút của cạnh cắt "và, nếu cần, hàng xóm của nó".

        Đầu vào:
            vertex_one thuộc partition_one.
            vertex_two thuộc partition_two.

        Bước làm (xét các nhóm từ 0 hop đến depth_search hop):
            Thử hai chiều:
                - Nhân bản vertex_one (kèm nhóm hàng xóm) sang partition_two.
                - Nhân bản vertex_two (kèm nhóm hàng xóm) sang partition_one.
            Hàng xóm được nhân bản kèm phải nằm cùng partition nguồn và chưa có bản sao ở đích.
            Phương án hợp lệ phải thỏa phương trình 1 (checkBalance) và 2 (checkMinPartition).
            Trong các phương án hợp lệ, chọn cut nhỏ nhất; hòa thì chọn ít bản sao hơn
            (replication làm tăng kích thước CSDL, nên chỉ kèm hàng xóm khi thật sự giảm thêm cut),
            rồi đến chiều được thử trước.

        Note:
            Hàm kiểm tra equation 1: checkBalance
            Hàm kiểm tra equation 2: checkMinPartition
        """
        graph = partition_scheme.heat_graph
        partitions = partition_scheme.partitions
        directions = [
            (vertex_one, partition_one, partition_two),
            (vertex_two, partition_two, partition_one),
        ]
        levels_by_direction = [
            _neighborhood_groups(graph, vertex, self.depth_search)
            for vertex, _, _ in directions
        ]

        best_key = None
        best_group = None
        baseline = self.calculateMinimumCut(partition_scheme)
        limit = (1 + self.workload_factor) * sum(data["weight"] for _, data in graph.nodes(data=True)) / len(partitions)
        loads = {site: sum(graph.nodes[v]["weight"] for v in members) for site, members in partitions.items()}
        for (vertex, source_partition, target_partition), levels in zip(directions, levels_by_direction):
            source = partitions.get(source_partition, set())
            target = partitions.get(target_partition, set())
            if any(load > limit for load in loads.values()):
                continue
            delta = _cut_delta(graph, partitions, source_partition, target_partition, replicate=True)
            for level in levels:
                for group in level:
                    group = list(dict.fromkeys(group))
                    neighbors = group[1:]
                    if any(n not in source or n in target for n in neighbors):
                        continue

                    if loads[target_partition] + sum(graph.nodes[v]["weight"] for v in group if v not in target) > limit:
                        continue
                    cut = baseline + delta(group)
                    if cut >= baseline:
                        continue
                    key = (cut, len(group))
                    if best_key is None or key < best_key:
                        best_key = key
                        best_group = (target_partition, group)
        if best_group is not None:
            target, group = best_group
            trial = PartitionScheme(graph, {pid: set(vs) for pid, vs in partitions.items()})
            for vertex in group:
                self.createReplication(trial, vertex, target)
            return trial

        # Không tìm được phương án hợp lệ
        return partition_scheme


    def run(self) -> PartitionScheme:
        # Xếp trọng số từ nhỏ đến lớn.
        G = copy.deepcopy(self.partition_scheme)
        criticalEdges = sorted(
            self.criticalEdges(G),
            key=lambda edge: edge[2],
            reverse=True
        )
        for ce in islice(criticalEdges, self.max_edges):
            u, v, weight = ce

            origin_partition = next(
                pid for pid, vertices in G.partitions.items()
                if u in vertices
            )
            target_partition = next(
                pid for pid, vertices in G.partitions.items()
                if v in vertices
            )

            chargeTestOrigin, origin_vertices  = self.explorePossibility(G, u, origin_partition, target_partition)
            chargeTestTarget, target_vertices =  self.explorePossibility(G, v, target_partition, origin_partition)

            if chargeTestOrigin < 0 and chargeTestTarget < 0:
                G = self.explorePossibilititesReplication(G, u, v, origin_partition, target_partition)
                continue

            # Phải tính current cut để xem có tối ưu trước khi di chuyển không?
            current_cut = self.calculateMinimumCut(G)
            if chargeTestTarget >= 0 and (chargeTestOrigin < 0 or chargeTestOrigin > chargeTestTarget):
                if chargeTestTarget < current_cut:
                    G = self.migrateTuple(G, target_vertices, target_partition, origin_partition)
            elif chargeTestOrigin >= 0:
                if chargeTestOrigin < current_cut:
                    G = self.migrateTuple(G, origin_vertices, origin_partition, target_partition)

        return G # type: ignore



class Partitioning(): # Algorithm 2
    def __init__(self, partition_scheme: PartitionScheme, site_num: int, workload_factor: float, distributed_percentage: float = 0.02, use_bpg: bool = False,
                 *, search_hops: int = 2, optimization_steps: int | None = None):
        self.partition_scheme = partition_scheme
        self.site_num = site_num
        self.workload_factor = workload_factor
        self.distributed_percentage = distributed_percentage
        self.use_bpg = use_bpg
        self.search_hops = search_hops
        self.optimization_steps = optimization_steps

    def getLoads(self, partition_scheme: PartitionScheme):
        loads = [
            sum(partition_scheme.heat_graph.nodes[v]["weight"] for v in vertices)
            for vertices in partition_scheme.partitions.values()
        ]
        return loads

    def getCriticalEdgesLoad(self, partition_scheme: PartitionScheme):
        calculator = PartitioningMinimumCutGraph(
            partition_scheme,
            self.workload_factor
        )
        return calculator.calculateMinimumCut(partition_scheme)

    def run(self, recursion_depth: int  = 20) -> PartitionScheme:
        current_scheme = self.partition_scheme
        print(f"Đang sao chép heat graph (độ sâu đệ quy còn lại: {recursion_depth})...", flush=True)
        G = copy.deepcopy(current_scheme)

        if recursion_depth == 0:
            return G

        loads = self.getLoads(G)
        minPartition = min(loads)
        maxPartition = max(loads)
        avgWorkload = sum(loads) / len(self.partition_scheme.partitions)

        if (maxPartition > (1 + self.workload_factor) * avgWorkload) or (minPartition < (1 - self.workload_factor) * avgWorkload):
            load_details = ", ".join(
                f"phân vùng {pid} = {load} lượt"
                for pid, load in zip(G.partitions, loads)
            )
            print(f"Đang cân bằng tải: {load_details}. Mỗi giao dịch tính 1 lượt cho mỗi block khác nhau được truy cập.", flush=True)
            if self.optimization_steps is None:
                G = PartitioningUnbalancedGraph(G, self.site_num, self.workload_factor).run()
            else:
                G = PartitioningUnbalancedGraph(G, self.site_num, self.workload_factor, self.search_hops,
                                                self.optimization_steps).run()

        """
        Tổng trọng số weight của tất cả các cạnh nối giữa 2
        partition khác nhau trong Heat Graph.
        """
        loads = self.getLoads(G)
        print("Đang tính tổng trọng số các cạnh giữa các phân vùng...", flush=True)
        criticalEdgesLoad = self.getCriticalEdgesLoad(G)
        if criticalEdgesLoad > self.distributed_percentage * sum(loads):
            print(f"Đang tối ưu lát cắt (trọng số hiện tại: {criticalEdgesLoad})...", flush=True)
            if self.optimization_steps is None:
                G = PartitioningMinimumCutGraph(G, self.workload_factor).run()
            else:
                G = PartitioningMinimumCutGraph(G, self.workload_factor, self.search_hops,
                                                self.optimization_steps).run()

        if len(G.partitions) == 1:
            if self.use_bpg:
                print(f"Đang chia thành {self.site_num} phân vùng bằng BPG...", flush=True)
                G = bpg_partition(G, site_num=self.site_num)
                # BPG labels start at 1. The pipeline uses zero-based site IDs.
                G.partitions = {
                    site: G.partitions.get(site + 1, set()) for site in range(self.site_num)
                }
            else:
                print(f"Đang chia thành {self.site_num} phân vùng bằng FirstPartitioning...", flush=True)
                G = FirstPartitioning(G, self.site_num).run()

        if G.partitions != self.partition_scheme.partitions or len(G.partitions) != self.site_num:
            G = Partitioning(G, self.site_num, self.workload_factor, self.distributed_percentage, self.use_bpg,
                             search_hops=self.search_hops, optimization_steps=self.optimization_steps
                             ).run(recursion_depth=recursion_depth - 1)

        return G
