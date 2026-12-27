import re
from typing import Any, Dict, List


def export_markdown(conv: Dict[str, Any], messages: List[Dict[str, Any]]) -> str:
    lines = [
        f"# {conv['title']}",
        "",
        f"- **研究分组**: {conv.get('folder', '默认研究')}",
        f"- **标签**: {', '.join(conv.get('tags', [])) or '无'}",
        f"- **创建时间**: {conv.get('created_at', '')}",
        f"- **更新时间**: {conv.get('updated_at', '')}",
        "",
        "---",
        "",
    ]
    for msg in messages:
        if msg["role"] == "user":
            lines.append("## 🧑 研究提问")
            if msg.get("attachments"):
                att_str = ", ".join(f"`{a.get('filename', '')}`" for a in msg["attachments"])
                lines.append(f"> 附件: {att_str}\n")
            lines.append(msg["content"])
        else:
            prov = msg.get("provider", "assistant").upper()
            model = f" ({msg['model_name']})" if msg.get("model_name") else ""
            adopted = "" if msg.get("adopted", True) else " *(未采纳为主线)*"
            lines.append(f"## 🤖 {prov}{model}{adopted}")
            lines.append(msg["content"])
        lines.append("\n---\n")
    return "\n".join(lines)


def _escape_latex_plain(text: str) -> str:
    """Lightly escape LaTeX special chars outside math blocks."""
    # Preserve $$...$$ and $...$ and fenced code blocks
    tokens = re.split(r"(```[\s\S]*?```|\$\$[\s\S]*?\$\$|\$[^\n$]+?\$)", text)
    out = []
    for tok in tokens:
        if tok.startswith("```"):
            code = re.sub(r"^```[^\n]*\n?", "", tok)
            code = re.sub(r"\n?```$", "", code)
            out.append("\\begin{verbatim}\n" + code + "\n\\end{verbatim}")
        elif tok.startswith("$$") or tok.startswith("$"):
            out.append(tok)
        else:
            s = tok
            s = s.replace("\\", "\\textbackslash{}")
            for ch in ("&", "%", "#", "_"):
                s = s.replace(ch, "\\" + ch)
            # Basic markdown headings/bold
            s = re.sub(r"^###\s+(.+)$", r"\\subsubsection*{\1}", s, flags=re.MULTILINE)
            s = re.sub(r"^##\s+(.+)$", r"\\subsection*{\1}", s, flags=re.MULTILINE)
            s = re.sub(r"\*\*(.+?)\*\*", r"\\textbf{\1}", s)
            out.append(s)
    return "".join(out)


def export_latex(conv: Dict[str, Any], messages: List[Dict[str, Any]]) -> str:
    title = _escape_latex_plain(conv["title"])
    header = rf"""\documentclass[11pt,a4paper]{{article}}
\usepackage{{ctex}}
\usepackage{{amsmath,amssymb,amsthm}}
\usepackage{{geometry}}
\usepackage{{hyperref}}
\geometry{{margin=2.5cm}}

\title{{{title}}}
\author{{ScholarDual 学术研究记录}}
\date{{{conv.get('updated_at', '')[:10]}}}

\begin{{document}}
\maketitle
"""
    body_parts = []
    turn_idx = 0
    for msg in messages:
        if msg["role"] == "user":
            turn_idx += 1
            body_parts.append(f"\\section{{提问 {turn_idx}}}\n" + _escape_latex_plain(msg["content"]))
        else:
            prov = msg.get("provider", "AI").upper()
            body_parts.append(f"\\subsection*{{{prov} 回答}}\n" + _escape_latex_plain(msg["content"]))
    return header + "\n\n".join(body_parts) + "\n\n\\end{document}\n"
