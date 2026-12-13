import unittest

from src.experiments.audit_partitioning import graph_stats
from src.newsql.partition_scheme import CreatePartitionScheme
from src.newsql.partitioning import _cut_weight


class PartitioningAuditTest(unittest.TestCase):
    def test_cut_matches_optimizer_for_repeated_access_and_replicas(self):
        tax = ("warehouse", (1,), "w_tax")
        ytd = ("warehouse", (1,), "w_ytd")
        balance = ("customer", (1, 2, 3), "c_balance")
        requests = [[tax, ytd, balance], [tax, balance]]
        graph = CreatePartitionScheme([
            {"ops": [{"table": table, "tuple_id": key, "attrs": [attr]}
                     for table, key, attr in fields]} for fields in requests
        ]).run().heat_graph
        owners = {tax: {0}, ytd: {1}, balance: {1}}
        for sites, expected, loads in [({0}, 2, [2, 3]), ({0, 1}, 0, [2, 5])]:
            owners[tax] = sites
            partitions = {0: set(), 1: set()}
            for vertex, data in graph.nodes(data=True):
                for site in owners[data["table"], data["tuple_id"], data["attrs"][0]]:
                    partitions[site].add(vertex)
            stats = graph_stats(requests, owners)
            self.assertEqual(stats["cut"], _cut_weight(graph, partitions))
            self.assertEqual(stats, {"cut": expected, "loads": loads})
