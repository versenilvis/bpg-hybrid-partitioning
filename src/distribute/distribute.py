"""
Lấy kết quả từ bpg và phân tán các datablock sang hai máy khác nhau.
"""
from dataclasses import dataclass
import json
import numpy as np


@dataclass
class Distribute: 
    datablock: list[dict] # datablock.json
    label_vector: np.ndarray

    """
    datablock:
    [
        {"block_id": 0, "table": "warehouse", "predicate": "(w_id = '2') IS NOT TRUE"},
        {"block_id": 1, "table": "warehouse", "predicate": "(w_id = '2') IS TRUE"},
        {"block_id": 2, "table": "item", "predicate": "(i_id = '14261') IS TRUE AND (i_id = '89446') IS NOT TRUE)
        {"block_id": 3, "table": "item", "predicate": "(i_id = '14261') IS TRUE AND (i_id = '89446') IS NOT TRUE)
    ]

    label_vector: [1,1,1,2,2,2,1,1,1]
    Giải thích:  
    - Label vector là kết quả đầu ra của thuật toán BPG.
    - Mỗi phần tử đại diện cho nhãn phân hoạch của một datablock tương ứng với thứ tự vertex trong ma trận đầu vào của BPG.
    - Label 1: Phân bổ datablock vào máy 1.
    - Label 2: Phân bổ datablock vào máy 2.
    """

    def datablock_mapping(self) -> dict[int, list[dict]]:
        """
        Từ label vector, map lại các datablock. VD:
        partition_scheme: dict[int, list[dict]] = {
            1: [ # Máy của Hoàng
                {"block_id": 0, "table": "warehouse", "predicate": "w_id = 1"},
                {"block_id": 2, "table": "item", "predicate": "i_id <= 100"}
            ],
            2: [ # Máy của Chương
                {"block_id": 1, "table": "warehouse", "predicate": "w_id = 2"},
                {"block_id": 3, "table": "item", "predicate": "i_id > 100"}
            ]
        }
        """
        raise NotImplementedError

    def distribute(self):
        """Phân tán datablock (phân mảnh ngang) dựa trên label vector."""
        """Điều chỉnh input ở đây cho thích hợp."""
        scheme = self.datablock_mapping()
        print(scheme) 
