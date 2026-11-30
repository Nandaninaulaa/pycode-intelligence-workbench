from typing import List
from pydantic import BaseModel, Field


class ProjectFileInput(BaseModel):
    path: str = Field(..., min_length=1, max_length=512)
    code: str


class ProjectAnalyzeRequest(BaseModel):
    project_id: str = Field(..., min_length=1, max_length=255)
    files: List[ProjectFileInput] = Field(..., min_length=1)


class ProjectAnalyzeResponse(BaseModel):
    success: bool
    project_id: str
    file_count: int
    resource_usage: dict
    project_statistics: dict
    files: list[dict]
    imports: list[dict]
    inter_module_calls: list[dict]
    unresolved: list[dict]
    analysis_complete: bool
    analysis_status: str
    limitations: list[str]
