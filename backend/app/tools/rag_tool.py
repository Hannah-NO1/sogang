from __future__ import annotations

from typing import Any, Dict, List


class RAGTool:
    """
    실제 구현에서는:
    - policy/contract/docs 인덱스 검색
    - doc_id, snippet, score, metadata 반환
    """
    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        # TODO: 실제 RAG 연결
        return [
            {
                "doc_id": "POLICY-001",
                "title": "Purchasing Policy v1",
                "snippet": "Single-vendor selection requires documented alternatives or sole-source justification...",
                "score": 0.82,
            }
        ]
