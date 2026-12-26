from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from redactor.config import load_config
from redactor.engine import RedactionEngine
from redactor.mapping import MappingStore

DEFAULT_RULES = ROOT / "rules"

# 全部为虚构测试数据，与任何真实人员、单位无关。
FAKE_TERMS = {
    "project_names.txt": ["清风文化长廊建设项目", "智慧园区一期工程"],
    "org_names.txt": ["青松建设有限公司", "南山监理有限公司", "ACME Testing Ltd"],
    "department_names.txt": ["综合办公室", "政策法规科", "某某工作领导小组"],
    "addresses.txt": ["清风路100号", "某某市政务服务中心三楼"],
    "person_names.txt": ["张晓明", "李芳", "青松"],
    "positions.txt": ["分管副局长", "项目负责人"],
    "custom_terms.txt": ["HT-2026-001", "ACME Lab"],
}


@pytest.fixture
def rules_path(tmp_path: Path) -> Path:
    target = tmp_path / "rules"
    shutil.copytree(DEFAULT_RULES, target)
    for name, terms in FAKE_TERMS.items():
        (target / "terms" / name).write_text("\n".join(terms) + "\n", encoding="utf-8")
    return target / "redaction.yaml"


@pytest.fixture
def engine_factory(rules_path: Path):
    def make(mapping_path: Path | None = None, *, allocate: bool = True) -> RedactionEngine:
        config = load_config(rules_path)
        if mapping_path is not None:
            mapping = MappingStore(config.token, mapping_path)
        else:
            mapping = MappingStore(config.token)
        return RedactionEngine(config, mapping, allocate_tokens=allocate)

    return make


@pytest.fixture
def engine(engine_factory) -> RedactionEngine:
    return engine_factory()
