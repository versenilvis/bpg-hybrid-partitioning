from __future__ import annotations
try:
    from . import config
    from .newsql.partition_scheme import PartitionScheme, CreatePartitionScheme
    from .newsql.partitioning import FirstPartitioning, Partitioning, PartitioningUnbalancedGraph, PartitioningMinimumCutGraph
    from .BPG.bpg import PartitionScheme_BPG, BregmanProximalGradient, BPG_PartitionScheme, bpg_partition
except ImportError:
    import config
    from newsql.partition_scheme import PartitionScheme, CreatePartitionScheme
    from newsql.partitioning import FirstPartitioning, Partitioning, PartitioningUnbalancedGraph, PartitioningMinimumCutGraph
    from BPG.bpg import PartitionScheme_BPG, BregmanProximalGradient, BPG_PartitionScheme, bpg_partition

__all__ = [
    'config',
    'PartitionScheme',
    'CreatePartitionScheme',
    'FirstPartitioning',
    'Partitioning',
    'PartitioningUnbalancedGraph',
    'PartitioningMinimumCutGraph',
    'PartitionScheme_BPG',
    'BPG_PartitionScheme',
    'BregmanProximalGradient',
    'bpg_partition',
]
