# Scholar · AI 学术研究工作台 (Claude × Codex)

**Scholar** 是一款面向科研人员的 Windows 桌面研究工作台，尤其适合理论物理、数学、量子信息及相关学科研究。它将本机安装的 **Claude Code CLI** 和 **OpenAI Codex CLI** 整合到同一个学术交互环境中，让研究者能够集中管理研究上下文、调用不同模型进行推导与计算，并比较其结果。

> Scholar is an academic research workspace that brings your own local Claude Code and OpenAI Codex installations together, with a focus on physics and mathematics research.

## 核心功能

- **双模型工作台**：在同一研究会话中切换 Claude 和 Codex，或并排请求两个模型独立回答同一问题，以辅助交叉验证。可选择哪些回答进入后续研究上下文。
- **学术公式与文件**：支持数学公式、LaTeX、PDF、Word、Excel/CSV、Jupyter Notebook、Markdown、科研代码及图片，便于开展论文阅读、理论推导和数值计算。
- **长程研究上下文**：估算上下文使用情况，提前提示上下文压力，并支持生成研究交接摘要以继续研究。
- **学术 Skills**：内置数理推导审查、论文深度精读、LaTeX 润色、实验设计与统计检验、文献综述等研究 Skills，也支持自定义及发现本机 Claude 和 Codex Skills。
- **本地研究资料管理**：使用 SQLite 持久化研究会话，提供分组、标签、搜索，以及 Markdown / LaTeX 导出。

## 账号与隐私

Scholar **不共享开发者的 Claude、ChatGPT 或 Codex 账号，也不提供免费的 AI 服务额度**。

- 每位用户需要自行安装官方 Claude Code CLI 和 Codex CLI，并使用自己的账号完成登录。
- Scholar 调用用户计算机上的 CLI，使用该用户自己的模型权限、订阅或 API 配置及相应额度。
- Scholar 的会话数据、附件和应用状态保存在本地的 `data/` 目录中；源码仓库不包含开发者的聊天记录、本地数据库、浏览器配置、虚拟环境或账号凭证。
- 模型请求仍由相应的 AI 服务处理；提供给模型的研究内容和附件可能发送至对应服务。请遵循所在机构及服务提供方的数据使用政策。

## 安装与启动（Windows）

1. 下载或克隆本仓库，进入 Scholar 项目目录。
2. 安装 Python（建议 3.11 或更高版本），以及官方 Claude Code CLI 和 Codex CLI。
3. 在项目目录打开 PowerShell，创建虚拟环境并安装依赖：

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

4. 根据官方 CLI 的提示登录自己的账号：

```powershell
claude
codex login
```

5. 双击 **Scholar.vbs** 启动独立桌面窗口，或双击 **Scholar.bat** 查看终端日志并启动。

## 项目定位

Scholar 不是新的基础模型，而是一个面向学术研究流程的独立、多模型工作台。它的目标是让科研人员利用自己已有的 AI 工具，系统地展开文献阅读、假设构建、理论推导、代码计算和结果复核。不同模型给出一致结果并不等于数学或物理证明，关键研究结论仍应独立检验。

本项目并非 Anthropic 或 OpenAI 的官方产品。
