# Scholar · AI 学术研究工作台 (Claude × Codex)

**Scholar** 是一款面向科研人员的研究工作台，适合理论物理、数学、量子信息及相关学科。它把 **Claude Code CLI** 和 **OpenAI Codex CLI** 放进同一个对话环境，可以分别提问，也可以让两个模型同时回答同一个问题，再对照结果。

现在的版本部署在你自己的云服务器上。手机、平板和电脑打开同一个网址，看到的是同一份对话和文件。

> Scholar is a self-hosted research workspace that brings your own Claude Code and OpenAI Codex CLIs together, with a focus on physics and mathematics. Run it on your server and use it from the browser, Android or Windows.

只想在一台 Windows 电脑上本地使用，请下载早期的桌面版 [v0.1.0](https://github.com/duyongbin0-hash/Scholar/releases/tag/v0.1.0)。

## 功能

- **双模型**：在同一对话中切换 Claude 和 Codex，或并排回答同一问题，并选择哪些回答进入后续上下文。Scholar 会记住上次使用的模型和强度。
- **公式与文件**：支持 LaTeX、PDF、Word、Excel/CSV、Jupyter Notebook、Markdown、科研代码和图片。
- **后台生成**：关掉页面后回答会继续生成，换一台设备也能接着看。
- **研究项目**：把对话按固定顺序放进项目，支持全文检索，可导出 Markdown 和 LaTeX，也能导入 ChatGPT 和 Claude 的历史对话。
- **学术 Skills**：内置数理推导审查、论文精读、LaTeX 润色、实验设计与统计检验、文献综述，可以自行增删。
- **文件与存储**：生成的文件直接下载到你的设备；可以查看服务器存储占用，并自动清理长期不用的文件。
- **回收站**：删除的对话保留 3 天，可以恢复；到期后连同文件彻底删除。
- **多端**：网页、安卓 App 和 Windows App。两个 App 都加载你服务器上的页面，界面更新不需要重装。

## 账号与隐私

Scholar **不提供 AI 账号或额度**。你需要在自己的服务器上安装官方 Claude Code CLI 和 Codex CLI，并用自己的账号登录。

- 对话、附件和设置保存在你服务器的数据目录中。本仓库不含任何聊天记录、数据库、密码、签名密钥或账号凭证。
- 网页用一个访问密码保护，服务器只保存加盐后的哈希值。
- 提问内容和附件会发送给对应的 AI 服务，请遵守所在机构和服务商的数据政策。

## 部署到服务器（Debian / Ubuntu）

下面以 `https://example.com/scholar/` 为例。需要一台有域名、HTTPS、nginx 和 sudo 的服务器，Python 3.11 或更高版本，内存建议 2 GB 以上。命令在仓库目录中以 root 身份执行。

**1. 账号、目录和依赖**

```bash
adduser --system --group --home /var/lib/scholar scholar
install -d /opt/scholar/site /opt/scholar/bin /opt/scholar/disk
install -d -o scholar -g scholar -m 700 /var/lib/scholar /var/lib/scholar/data
install -d -g scholar -m 750 /etc/scholar
cp -r app static /opt/scholar/site/
cp -r skills /var/lib/scholar/ && chown -R scholar:scholar /var/lib/scholar/skills
python3 -m venv /opt/scholar/venv
/opt/scholar/venv/bin/pip install -r requirements.txt
```

**2. 两个 CLI**

按官方说明安装 Claude Code CLI 和 Codex CLI，再把程序链接到 `/opt/scholar/bin/claude` 和 `/opt/scholar/bin/codex`。`scholar` 用户需要能读取并执行它们。服务看不到 `/home` 和 `/root`，所以程序不要装在这两个位置。

**3. 服务**

```bash
install -m 755 deploy/scholar-login deploy/scholar-password deploy/scholar-setup /usr/local/sbin/
install -m 644 deploy/scholar_disk.py /opt/scholar/disk/
install -m 644 deploy/scholar.service deploy/scholar-disk.socket deploy/scholar-disk@.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now scholar.service scholar-disk.socket
```

`deploy/scholar.service` 禁止访问内网地址。如果你的服务器使用内网 DNS，在 `IPAddressAllow` 里加上它的地址。`deploy/scholar_disk.py` 给出可清理文件的建议，里面的目录规则请按你的服务器修改。

**4. nginx**

在 `http` 段加入登录限速，再把 `deploy/nginx-scholar.conf` 的内容放进你的 HTTPS `server` 段，然后重新加载 nginx：

```nginx
limit_req_zone $binary_remote_addr zone=scholar_login:10m rate=10r/m;
```

**5. 设置密码并登录 CLI**

```bash
scholar-setup
```

它会依次引导你设置访问密码、登录 Codex 和 Claude。以后可以单独运行 `scholar-password`、`scholar-login claude` 或 `scholar-login codex`。

## 构建 App（可选）

先把源码里的 `example.com` 换成你的域名，再构建：

- **Windows**：`apps/windows/Scholar.cs`。从 NuGet 下载 `Microsoft.Web.WebView2`，把内容解压到 `apps/windows/webview2/`，运行 `build.ps1`。
- **安卓**：`apps/android/src/com/duyongbin/scholar/MainActivity.java`。需要 aapt2、zipalign、apksigner、R8 和 `android.jar`，并准备自己的签名密钥，用法见 `apps/android/build.sh` 开头。

把得到的 `Scholar-Setup.exe` 和 `Scholar.apk` 放进 `/opt/scholar/site/downloads/`，就能从 `/scholar/download/` 下载。

## 测试

```bash
python -m pip install -r requirements.txt httpx
python tests/test_cloud.py
python tests/test_disk_helper.py
```

测试使用临时目录，不会调用真实模型。`test_disk_helper.py` 只能在 Linux 上运行。

## 第三方组件

`static/vendor/` 包含 [KaTeX](https://github.com/KaTeX/KaTeX)（MIT）、[marked](https://github.com/markedjs/marked)（MIT）和 [highlight.js](https://github.com/highlightjs/highlight.js)（BSD-3-Clause）。

## 说明

两个模型给出一致结果不等于数学或物理证明，关键结论仍需独立检验。本项目不是 Anthropic 或 OpenAI 的官方产品。
