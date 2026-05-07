"""
schemas/failure_mode_schema.py
v8.2 — MDT 失败模式分类体系

用于标准化记录审计发现的失败类型，辅助后续消融实验分析。
"""

from enum import Enum
from typing import List, Optional
from pydantic import BaseModel, Field

class FailureCategory(str, Enum):
    HALLUCINATION = "hallucination"               # 幻觉（捏造引用或 PMID）
    WRONG_EBM = "wrong_ebm"                       # EBM 等级标注错误
    UNSUPPORTED = "unsupported"                   # 引用存在但不支撑声明内容
    SAFETY_VIOLATION = "safety_violation"         # 违反安全不变量
    INCOMPLETE_ANALYSIS = "incomplete_analysis"   # 分析不完整（漏掉关键特征）
    METHOD_CONFLICT = "method_conflict"           # 专科间方法论冲突
    LOGIC_ERROR = "logic_error"                   # 临床逻辑推理错误
    OUTDATED_GUIDELINE = "outdated_guideline"     # 使用了旧版指南
    SCHEMA_VIOLATION = "schema_violation"         # 输出格式不符合要求

class FailureRecord(BaseModel):
    """单条失败记录"""
    category: FailureCategory = Field(..., description="失败类别")
    agent_name: str = Field(..., description="责任 SubAgent 名称")
    claim_index: Optional[int] = Field(None, description="对应的 CitedClaim 索引")
    description: str = Field(..., description="详细错误描述")
    remediation_status: str = Field("pending", description="修复状态 (pending/fixed/rejected)")
    propagation_path: List[str] = Field(default_factory=list, description="错误传播链")

class SessionFailureSummary(BaseModel):
    """会话级失败汇总"""
    patient_id: str
    total_failures: int
    high_risk_failures: int
    records: List[FailureRecord] = Field(default_factory=list)
    final_audit_status: str = Field(..., description="最终审计结论 (PASS/FAIL)")
