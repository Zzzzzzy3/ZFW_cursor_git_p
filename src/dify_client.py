from __future__ import annotations

from typing import Any, Dict, Optional

import requests


class DifyClient:
    """封装 Dify 知识库相关 API 请求。"""

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    # -------- 知识库（数据集） --------
    def get_dataset_detail(self, dataset_id: str) -> Dict[str, Any]:
        url = f"{self.base_url}/datasets/{dataset_id}"
        resp = requests.get(url, headers=self.headers, timeout=15)
        resp.raise_for_status()
        return resp.json()
    def list_datasets(self) -> Dict[str, Any]:
        url = f"{self.base_url}/datasets"
        resp = requests.get(url, headers=self.headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def create_dataset(self, name: str, description: str = "") -> Dict[str, Any]:
        url = f"{self.base_url}/datasets"
        data = {"name": name, "description": description}
        resp = requests.post(url, headers=self.headers, json=data, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def update_dataset(
        self, dataset_id: str, name: Optional[str] = None, description: Optional[str] = None
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/datasets/{dataset_id}"
        body: Dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if description is not None:
            body["description"] = description
        resp = requests.patch(url, headers=self.headers, json=body, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def delete_dataset(self, dataset_id: str) -> None:
        url = f"{self.base_url}/datasets/{dataset_id}"
        resp = requests.delete(url, headers=self.headers, timeout=15)
        resp.raise_for_status()

    # -------- 文档 --------
    def list_documents(self, dataset_id: str) -> Dict[str, Any]:
        url = f"{self.base_url}/datasets/{dataset_id}/documents"
        resp = requests.get(url, headers=self.headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def create_document_by_text(
        self,
        dataset_id: str,
        name: str,
        text: str,
        *,
        indexing_technique: str = "high_quality",
        process_mode: str = "automatic",
        doc_language: Optional[str] = None,
        extra_rules: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/datasets/{dataset_id}/document/create-by-text"
        data: Dict[str, Any] = {
            "name": name,
            "text": text,
            "indexing_technique": indexing_technique,
            "process_rule": {"mode": process_mode},
        }
        if doc_language:
            data["doc_language"] = doc_language
        if extra_rules:
            data["process_rule"].update(extra_rules)
        resp = requests.post(url, headers=self.headers, json=data, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def update_document_by_text(
        self,
        dataset_id: str,
        document_id: str,
        *,
        name: Optional[str] = None,
        text: Optional[str] = None,
    ) -> Dict[str, Any]:
        url = (
            f"{self.base_url}/datasets/{dataset_id}/documents/"
            f"{document_id}/update-by-text"
        )
        body: Dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if text is not None:
            body["text"] = text
        resp = requests.post(url, headers=self.headers, json=body, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def delete_document(self, dataset_id: str, document_id: str) -> None:
        url = f"{self.base_url}/datasets/{dataset_id}/documents/{document_id}"
        resp = requests.delete(url, headers=self.headers, timeout=15)
        resp.raise_for_status()

    # -------- 文档块（segments） --------
    def list_segments(self, dataset_id: str, document_id: str) -> Dict[str, Any]:
        url = f"{self.base_url}/datasets/{dataset_id}/documents/{document_id}/segments"
        resp = requests.get(url, headers=self.headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def create_segment(self, dataset_id: str, document_id: str, text: str) -> Dict[str, Any]:
        """向文档添加块。

        严格按照官方文档：
        POST /datasets/{dataset_id}/documents/{document_id}/segments
        Body:
        {
          "segments": [
            {
              "content": "...",
              "answer": "...",
              "keywords": [...]
            }
          ]
        }
        这里只填充 content，其它字段留空。
        参考：https://docs.dify.ai/api-reference/%E6%96%87%E6%A1%A3%E5%9D%97/%E5%90%91%E6%96%87%E6%A1%A3%E6%B7%BB%E5%8A%A0%E5%9D%97
        """
        url = f"{self.base_url}/datasets/{dataset_id}/documents/{document_id}/segments"
        payload = {
            "segments": [
                {
                    "content": text,
                }
            ]
        }
        resp = requests.post(url, headers=self.headers, json=payload, timeout=15)
        resp.raise_for_status()
        return resp.json()

    def update_segment(
        self, dataset_id: str, document_id: str, segment_id: str, text: str
    ) -> Dict[str, Any]:
        url = (
            f"{self.base_url}/datasets/{dataset_id}/documents/"
            f"{document_id}/segments/{segment_id}"
        )
        data = {"segment": {"content": text}}
        resp = requests.post(url, headers=self.headers, json=data, timeout=15)
        resp.raise_for_status()
        return resp.json()


    def delete_segment(self, dataset_id: str, document_id: str, segment_id: str) -> None:
        url = (
            f"{self.base_url}/datasets/{dataset_id}/documents/"
            f"{document_id}/segments/{segment_id}"
        )
        resp = requests.delete(url, headers=self.headers, timeout=15)
        resp.raise_for_status()

    # -------- 工作流 (Workflows) --------
    def run_workflow(
        self, inputs: Dict[str, Any], user_id: str = "abc-123", stream: bool = False
    ) -> Dict[str, Any]:
        """执行工作流。"""
        url = f"{self.base_url}/workflows/run"
        data = {
            "inputs": inputs,
            "response_mode": "streaming" if stream else "blocking",
            "user": user_id,
        }
        # 增加超时以避免长任务失败
        resp = requests.post(url, headers=self.headers, json=data, timeout=300)
        resp.raise_for_status()
        return resp.json()

    def get_workflow_logs(
        self, user_id: str, page: int = 1, limit: int = 20
    ) -> Dict[str, Any]:
        """获取工作流日志。"""
        url = f"{self.base_url}/workflows/logs"
        # keyword 参数可能导致搜不到结果，移除它以获取所有日志
        params = {"page": page, "limit": limit}
        resp = requests.get(url, headers=self.headers, params=params, timeout=30)
        resp.raise_for_status()
        return resp.json()

