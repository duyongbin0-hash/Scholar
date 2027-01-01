import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .file_parser import estimate_tokens

BASE_DIR = Path(__file__).resolve().parent.parent
LOCAL_SKILLS_DIR = Path(os.environ.get("SCHOLAR_SKILLS_DIR") or BASE_DIR / "skills")
LOCAL_SKILLS_DIR.mkdir(parents=True, exist_ok=True)


def _parse_frontmatter(text: str, fallback_name: str) -> Dict[str, str]:
    name = fallback_name
    description = ""
    body = text.strip()

    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, flags=re.DOTALL)
    if m:
        fm, rest = m.group(1), m.group(2)
        body = rest.strip()
        for line in fm.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip().lower()
                v = v.strip().strip('"').strip("'")
                if k == "name" and v:
                    name = v
                elif k == "description" and v:
                    description = v
    if not description:
        first_line = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
        description = first_line[:90]
    return {"name": name, "description": description, "content": body}


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", name.strip()).strip("-")
    return slug or "custom-skill"


def ensure_default_skills() -> None:
    if any(LOCAL_SKILLS_DIR.glob("*.md")):
        return

    defaults = {
        "math-rigor.md": """---
name: 数理推导与严谨性审查
description: 逐步检验定理证明、假设条件、边界情况与符号一致性
---
# 数理推导与严谨性审查协议

在回答涉及数学证明、物理推导或算法复杂度分析的问题时，请严格遵循以下步骤：
1. **明确前提与符号定义**：先列出所有变量、空间、测度或假设条件，检查是否存在隐含假设（如连续性、凸性、独立同分布、可微性等）。
2. **分步推导**：每一步变形都要注明依据（引理、不等式名称、泰勒展开阶数等），禁止跳步。
3. **反例与边界检验**：主动检查极端情况（$n \\to \\infty$、$x = 0$、退化矩阵、边界点等），验证结论是否依然成立。
4. **漏洞定位**：如果是审查用户给出的证明，请直接指出最薄弱的推理环节，并给出修补方案。
""",
        "paper-deep-read.md": """---
name: 论文深度精读与批判
description: 结构化拆解上传论文的核心贡献、方法缺陷、实验漏洞与复现要点
---
# 论文深度精读与审稿人视角

分析上传的论文或段落时，请按以下结构输出：
1. **一句话核心贡献（TL;DR）**：它到底解决了什么别人没解决的问题？
2. **方法论拆解**：用清晰的公式或流程图梳理核心方法，区分“真正的新意”与“工程包装”。
3. **审稿人式批判（Weaknesses）**：指出理论假设过强、基线对比不公、消融实验缺失或数据泄露风险。
4. **可延伸的研究思路**：给出 2-3 个基于该论文可以进一步改进或做后续研究的切入点。
""",
        "latex-polish.md": """---
name: 学术写作与 LaTeX 润色
description: 提升中英文论文表达的学术规范性、逻辑流畅度与 LaTeX 排版质量
---
# 学术写作与 LaTeX 润色规范

1. **学术语体**：消除口语化与模糊表述，增强因果衔接与客观性（符合顶会/顶刊如 Nature/NeurIPS/IEEE/ACM 风格）。
2. **保留原意与技术精度**：不得擅自改变专业术语、实验数值或数学含义。
3. **输出对照**：给出修改后的完整段落（带规范 LaTeX），并用简短条目说明关键修改理由（如逻辑精简、句式升级、符号统一）。
4. **公式排版规范**：区分正体算子（`\\mathrm{d}`, `\\arg\\min`, `\\mathbb{E}`）与斜体变量，长公式使用 `aligned` 环境。
""",
        "experiment-stats.md": """---
name: 实验设计与统计检验
description: 设计严谨的对照组、消融实验、显著性检验与科研可视化方案
---
# 实验设计与统计严谨性指南

1. **变量控制**：明确自变量、因变量与混淆变量，设计合理的对照组与消融实验（Ablation Study）。
2. **统计显著性**：拒绝只看均值，给出合适的统计检验方法（t-test、Wilcoxon、ANOVA、置信区间、效应量 Cohen's d、多重检验校正等）。
3. **可复现代码**：如涉及数据分析或绘图，优先提供可直接运行的 Python（`numpy`/`scipy`/`matplotlib`/`seaborn`）代码，注重出版级图表规范。
""",
        "literature-synthesis.md": """---
name: 文献综述与研究空白提炼
description: 横向对比多篇文献的技术路线、构建演进脉络并识别 Research Gap
---
# 文献综述与研究空白提炼

1. **分类框架（Taxonomy）**：先建立清晰的分类维度（如按建模范式、假设强度、计算复杂度、适用场景）。
2. **横向对比表**：用 Markdown 表格对比各方法的核心思想、优势、局限与适用边界。
3. **演进脉络与空白（Research Gap）**：总结当前领域的共识与尚未解决的根本矛盾，提出具有发表潜力的研究问题（Research Questions）。
""",
    }
    for fname, content in defaults.items():
        (LOCAL_SKILLS_DIR / fname).write_text(content, encoding="utf-8")


def list_skills() -> List[Dict[str, Any]]:
    ensure_default_skills()
    skills: List[Dict[str, Any]] = []

    # 1. Local app skills
    for path in sorted(LOCAL_SKILLS_DIR.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        parsed = _parse_frontmatter(raw, path.stem)
        skills.append(
            {
                "id": f"local:{path.stem}",
                "name": parsed["name"],
                "description": parsed["description"],
                "content": parsed["content"],
                "raw": raw,
                "source": "local",
                "editable": True,
                "path": str(path),
                "token_estimate": estimate_tokens(parsed["content"]),
            }
        )

    # 2. Discover user's ~/.claude/skills and ~/.codex/skills (read-only)
    home = Path.home()
    for label, root in [("claude", home / ".claude" / "skills"), ("codex", home / ".codex" / "skills")]:
        if not root.exists():
            continue
        for skill_file in sorted(root.rglob("SKILL.md")):
            try:
                raw = skill_file.read_text(encoding="utf-8")
                folder_name = skill_file.parent.name
                parsed = _parse_frontmatter(raw, folder_name)
                skills.append(
                    {
                        "id": f"{label}:{folder_name}",
                        "name": parsed["name"],
                        "description": parsed["description"],
                        "content": parsed["content"],
                        "raw": raw,
                        "source": label,
                        "editable": False,
                        "path": str(skill_file),
                        "token_estimate": estimate_tokens(parsed["content"]),
                    }
                )
            except Exception:
                continue

    return skills


def get_skills_by_ids(skill_ids: List[str]) -> List[Dict[str, Any]]:
    if not skill_ids:
        return []
    wanted = set(skill_ids)
    return [s for s in list_skills() if s["id"] in wanted]


def save_local_skill(name: str, description: str, content: str, skill_id: Optional[str] = None) -> Dict[str, Any]:
    ensure_default_skills()
    if skill_id and skill_id.startswith("local:"):
        slug = Path(skill_id.split(":", 1)[1]).name
    else:
        slug = _slugify(name)
    path = LOCAL_SKILLS_DIR / f"{slug}.md"
    raw = f"---\nname: {name.strip()}\ndescription: {description.strip()}\n---\n\n{content.strip()}\n"
    path.write_text(raw, encoding="utf-8")
    parsed = _parse_frontmatter(raw, slug)
    return {
        "id": f"local:{slug}",
        "name": parsed["name"],
        "description": parsed["description"],
        "content": parsed["content"],
        "raw": raw,
        "source": "local",
        "editable": True,
        "path": str(path),
        "token_estimate": estimate_tokens(parsed["content"]),
    }


def delete_local_skill(skill_id: str) -> bool:
    if not skill_id.startswith("local:"):
        return False
    slug = Path(skill_id.split(":", 1)[1]).name
    path = LOCAL_SKILLS_DIR / f"{slug}.md"
    if path.exists():
        path.unlink()
        return True
    return False
