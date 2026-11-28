"""用名次比较不同检索阶段，原始分数展示在悬停提示。"""

from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

STAGES = {"keyword": "关键词", "vector": "向量", "rrf": "RRF", "rerank": "精排 / MMR"}


class TracePanel(QTableWidget):
    def __init__(self):
        super().__init__(0, len(STAGES) + 1)
        self.setHorizontalHeaderLabels(["片段", *STAGES.values()])
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setMinimumHeight(135)
        self.stages = {}

    def reset_trace(self):
        self.stages.clear()
        self.setRowCount(0)

    def update_stage(self, event):
        self.stages[event["stage"]] = (
            event["status"], {item["chunk_id"]: item for item in event["items"]},
        )
        keys = list(dict.fromkeys(
            key for _, items in self.stages.values() for key in items
        ))
        self.setRowCount(len(keys))
        for row, key in enumerate(keys):
            self.setItem(row, 0, QTableWidgetItem(key.rsplit("\\", 1)[-1]))
            for col, stage in enumerate(STAGES, 1):
                status, items = self.stages.get(stage, ("waiting", {}))
                info = items.get(key)
                if info:
                    cell = QTableWidgetItem(str(info["rank"]))
                    cell.setToolTip(f'原始分数 {info["score"]:.6g}\n{info["detail"]}')
                else:
                    cell = QTableWidgetItem({
                        "waiting": "等待中", "skipped": "已跳过", "complete": "未入榜",
                    }[status])
                self.setItem(row, col, cell)
