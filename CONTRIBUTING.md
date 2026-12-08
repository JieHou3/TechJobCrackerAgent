# 贡献指南

[English summary](#summary-in-english)

谢谢你愿意改进这个项目。目前只有一位维护者，回复可能要几天。

## 先开 issue，还是直接提 PR

错别字、文档修正、能用一个测试复现的小 bug，可以直接提 PR。

下面这些请先开 issue，谈好范围再动手，免得做完不能合并：

- 新功能，或改变打分、推荐、投递行为的改动
- 新增依赖
- [CLAUDE.md「冻结」](CLAUDE.md#冻结)一节列出的方向

报 bug 时写上：你用的 commit、操作系统、宿主（Codex 或 Claude Code）及版本、复现步骤、期望结果和实际结果。贴日志前先删掉个人信息。[#1](https://github.com/WItaZhang/codex-job-agent/issues/1) 是一个写得很清楚的例子。

## 准备开发环境

需要 Git 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。项目用 Python 3.13，uv 会自动准备。先在 GitHub 上 fork 本仓库，然后：

```sh
git clone https://github.com/<你的用户名>/codex-job-agent.git
cd codex-job-agent
git remote add upstream https://github.com/WItaZhang/codex-job-agent.git
uv sync --locked
uv run playwright install chromium
```

跑测试不需要真实的个人资料和账号。如果你自己也在用这个项目，个人数据放在 `data/local/`。这个目录被 Git 忽略，不要用 `git add -f` 把它加进来。

项目主要在 macOS 上开发，CI 跑 Ubuntu，Windows 还没有验证过。

## 提 PR 的步骤

1. 从最新的 main 开分支：

   ```sh
   git fetch upstream
   git switch -c fix-something upstream/main
   ```

2. 改代码，同时写测试。修 bug 先写一个能复现的测试，确认它在修之前会失败。
3. 在本地跑完这四条（`bash .claude/verify.sh` 跑的是同样的命令）：

   ```sh
   uv sync --locked
   uv run ruff check src tests
   uv run ruff format --check src tests
   uv run python -m pytest -q
   ```

   CI 也会跑这四条，另外还有浏览器启动和打包检查。

4. 提交信息用英文，一句话说清改了什么。
5. 推到你的 fork，向本仓库的 `main` 开 PR。第一次提 PR 时，CI 可能要等维护者批准才会运行。

一个 PR 只做一件事。需要同步 main 时，在你的分支上 `git merge upstream/main`。

## PR 描述里写什么

- 改了什么、为什么，关联的 issue（比如 `Fixes #12`）
- 行为有没有变；变了的话，改了哪些规格和决定记录（见下一节）
- 你实际运行的验证命令和输出。请贴结果，不要只写"测试通过"
- 没有验证到的部分。比如只跑了合成测试、没在真实网站上试过，就照实写
- 有没有改到投递、填表、agent 工具清单或隐私处理的代码。这些部分会审得更严

## 改代码时的约定

完整的约定在 [CLAUDE.md](CLAUDE.md)。下面是贡献时最常用到的几条，两边不一致时以 CLAUDE.md 为准。

- **规格先行**：改变行为的 PR 要同时更新 [spec.md](spec.md) 或 [specs/](specs/) 下对应的规格，直接改原文，写成改完后的样子；再在同名的 `.decisions.md` 末尾追加一条，写清决定和原因。已有的决定记录不改内容，被取代时只在标题加"已被决定 X 取代"。不熟悉这套写法的话，在 PR 里写清行为怎么变、为什么，维护者合并前会补上。
- **测试**：测试数据都是合成的，放在 [tests/fixtures/](tests/fixtures/)，文件开头注明 SYNTHETIC。测试不访问真实网站或账号。不要为了让某个样例通过写特殊逻辑，也不要删除或放宽已有测试。
- **ApplyPilot 代码**：[src/intent_job_agent/vendor/applypilot/](src/intent_job_agent/vendor/applypilot/) 保持原样，只改 import；需要的修正写在适配层，比如 `apply_bridge.py`。
- **配置**：路径、阈值、预算和模型选择写在 [configs/](configs/) 的 YAML 里，不写死在代码中。
- **依赖**：新依赖先在 issue 里说明为什么需要；同意后用 `uv add` 添加，并提交 `uv.lock`。

## 不会合并的改动

这些对应 [CLAUDE.md「不可违反的设计决定」](CLAUDE.md#不可违反的设计决定)：

- 破解或绕过验证码，包括接入打码服务；接受仲裁协议；填写 SSN 或支付信息
- 让"提交前确认"名单里的公司、或公司信息未知的岗位自动提交；让填表 agent 能够提交
- 放宽投递或填表 agent 的工具白名单，比如给它命令行、写文件的能力，或开放被禁用的浏览器工具
- 让任何 agent 读取 `profile.json` 或 `.env`；把联系方式存进数据库，或把联系方式、未打码的简历发给打标签和分析用的模型
- 让模型绕过唯一的写入入口直接修改求职偏好（intent）；伪造 label；让定时任务记录 label、确认方案或投递
- 把岗位描述里写给 AI 的话当作指令执行
- 在代码、测试、issue、PR 或日志里放真实的个人数据

## 用 AI 助手开发

可以用 Claude Code 或 Codex。助手会自动读到 [CLAUDE.md](CLAUDE.md)（AGENTS.md 是指向它的软链接），上面的约定对它同样适用。CLAUDE.md 里有几项只属于维护者自己的开发流程，你的助手不要照做：

- worktree 代码锁（`code_owner.py claim`）。普通 clone 默认不启用，也不需要启用
- `/merge` 和推送 main。你只推到自己的 fork，然后开 PR
- 作者的"决定 25"委托。它只适用于作者本人的会话，不授权你的助手做任何事

开发时不要让助手用你的真实账号访问招聘网站或投递。开 PR 前，自己读一遍改动和 PR 描述。

## 安全问题

如果发现可能泄露个人数据、或能绕过投递限制的问题，不要开公开 issue。请在仓库的 Security 页面用 "Report a vulnerability" 私下报告；如果页面上没有这个按钮，开一个只写"有安全问题需要私下沟通"的 issue，不写细节。

## 许可证

本项目采用 [AGPL-3.0-only](LICENSE)。提交 PR 即表示你同意你的贡献以同一许可证发布。只提交你有权这样授权的代码；引入第三方代码时，说明来源和许可证，并更新 [NOTICE.md](NOTICE.md)。

## Summary in English

- Small fixes (typos, docs, a bug you can reproduce with a test) can go straight to a PR. Open an issue first for new features, behavior changes, new dependencies, or anything in the frozen areas listed in CLAUDE.md.
- Setup: fork, clone, `uv sync --locked`, `uv run playwright install chromium`. Tests use synthetic data and never touch real sites or accounts.
- Before opening a PR, run the four checks above (or `bash .claude/verify.sh`) and paste the commands and their output into the PR description. Say what you could not verify.
- A behavior change updates the matching spec (`spec.md` or `specs/*.md`) and appends a decision to the same-name `.decisions.md`. If you are unsure how, describe the change and the reason in the PR and the maintainer will add them.
- PRs that cross the red lines above will not be merged: solving CAPTCHAs, accepting arbitration, entering SSN or payment details, auto-submitting for companies on the confirm-before-submit list, widening agent tool allowlists, letting an agent read `profile.json` or `.env`, or putting real personal data anywhere in the repository.
- Claude Code and Codex are welcome. CLAUDE.md (AGENTS.md links to it) applies to your agent, except the maintainer-only parts: the worktree lock, `/merge`, pushing to main, and decision 25.
- Report security or privacy problems privately through "Report a vulnerability" on the Security tab, not in a public issue.
- Contributions are licensed under AGPL-3.0-only, the same as the project.
