from typing import Literal

from pydantic import Field, model_validator

from nanobot.config_base import Base


class FileToolsConfig(Base):
    """Filesystem tools configuration."""

    enable: bool = True
    knowledge_search: bool = False
    knowledge_embedding: str = ""
    knowledge_reranker: str = ""
    knowledge_memory_guard: bool = False
    knowledge_chunk_size: int = Field(500, ge=64, le=1000)
    knowledge_chunk_strategy: Literal["fixed", "sentence"] = "fixed"
    knowledge_chunk_overlap: int = Field(50, ge=0)
    knowledge_headings: bool = False
    knowledge_parent_chars: int = Field(0, ge=0, le=1200)
    knowledge_query_expansion: bool = False
    knowledge_min_similarity: float = Field(-1.0, ge=-1, le=1)

    @model_validator(mode="after")
    def check_overlap(self):
        if self.knowledge_chunk_overlap * 2 > self.knowledge_chunk_size:
            raise ValueError("分块重叠长度不能超过块长的一半")
        return self
