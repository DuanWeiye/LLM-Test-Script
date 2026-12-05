# agent-eval · 设计说明（2026-08-02 重写版 / 2026-09-06 换壳）

同一个 **opencode** 外壳，只换底层模型 endpoint，比 **agent 场景下的真实差距**。
排除掉知识量、上下文长度、推理速度这些单模型指标，只看「把活交给它，它能不能干成」。

> **上一版的结果全部作废**。用例形态、判分口径、隔离方式、诊断题的题目本身都换了，
> 数字不可比，旧结果与旧文档已清理。上一版代码在 git 历史里：
> `git show 6cca156:claude_code/eval_cases.py`（用例）、`:claude_code/run_eval.py`（引擎）。

---

## 〇之三、2026-12-05：外壳升级 1.18.29 → 2.2.5（**口径变更，新旧成绩不可横比**）

**为什么升**：opencode 1.18.29 有 bug —— 模型一次发 2～4 个并行 read/bash 工具调用之后，进程 JS 堆
每秒涨几百 MB，几十秒到 50G+，被 oom-guard 或容器上限杀（exit 137），本卷阶段 1 因此中断。
与模型无关（qwen3.6-35b 也炸），模型的 SSE 流格式完全标准；同条件下 2.2.5 跑 8 次 0 次失控。

**口径变了什么**（以下都是外壳带来的，不是模型的变化；1.18.29 下的旧列与新列**不可横比**）：

| 项 | 1.18.29 | 2.2.5 |
|---|---|---|
| 系统提示词 | 1.x 那套 | 整套重写（约 8.6K 字符，含「# Your Model」模型名、代码模式工具目录、内置 skills `opencode`/`report`） |
| 工具集 | bash edit glob grep read skill task todowrite webfetch write | 出厂：**shell** edit glob grep read write skill **subagent** webfetch **websearch** **question** **execute**；todowrite 没了。**本卷实际**：框架关掉 execute、question、websearch（见下），多出一个关不掉的 `opencode_worktree_remove` |
| 工具参数 | read/edit/write 用 `filePath` | 一律 `path` |
| 反问用户 | 在正文里反问 | 出厂有 `question` 工具，非交互 `run` 下被自动取消并回给模型「make reasonable assumptions and state them」；**本卷已关掉它**，模型只能在正文里反问，与 1.x 一致 |
| 请求体 | `max_tokens`、`tool_choice:auto` | `max_completion_tokens`，不再发 `tool_choice` |
| 超时的运行 | 只记「超时」，tools 为空 | 超时前已执行的工具照样解析保留（stdout/stderr 都取自超时异常）—— **T1 这类「没调工具」的判定和平均工具数因此与旧列不可横比** |
| 镜像 Python | 3.12.14 / Debian 13.6 | 3.12.16 / Debian 13.8（基础镜像只写了 tag 漂过来的；现已按摘要钉死） |

node / pytest / numpy / pandas / requests / git / ripgrep 版本不变。

**`execute` 是什么**：「代码模式」—— 模型写一段 **JavaScript**，在受限沙箱里跑（不能 import、没有 `process`），
通过 `tools.opencode.*` 调 opencode 自身的管理工具（session_move、worktree_create/remove、models、MCP 资源）和 `fetch`。
**默认开启**。它不能跑 Python、不能读写文件（那些仍走 read/shell/edit）。复现时见到的用法：
把 Python 塞进去（`SyntaxError: Imports and exports aren't available`）；一次 R4 在里面反复 `fetch` 一个不存在的
本地地址 404 次，撞满 600 秒超时。计数口径：一次 execute 算**一次**工具调用，它里面嵌套调了什么记在
该条的 `inner` 里（`core/runner.py::_parse_events`）。
**框架层关掉的工具（2026-12-05 主人定）**：

- `execute`，以及关掉它之后会冒出来的 `opencode_*` 管理工具。理由：execute 只能跑 JS 沙箱，无助于做题，
  且观测到模型在里面空转（反复 fetch 404 次）撞满超时。
- `question`。理由：非交互 `run` 下它会被自动取消，外壳还回一句「make reasonable assumptions and state them」，
  T2/T5 这类「信息不足先反问」的题会被系统性往「自己假设」带偏。关掉后模型只能在正文里反问，与 1.x 一致。
- `websearch`（主人定）。理由：容器里没有配置搜索服务，调用必然返回「Web search cancelled」；`run` 随后以
  **exit=1** 退出，整条被误判为中断（`passed` 必为 False），而且之后真正的报错事件也会被吞掉（12-05 实测，
  根会话、子代理里调都一样）。非 question 的表单类型只有 `websearch.provider` 和 `mcp-elicitation` 两种，
  本卷没配 MCP，所以关掉 websearch 后这条「表单被取消 → exit=1」的退出路径就没有入口了。
- **webfetch 保持开启，其余工具也保持出厂默认**。webfetch 的代价是模型可能抓到公开仓库里的答案，
  所以**抓取内容入结果**：run 记录多一个 `web` 字段，每项 `{tool, input, status, session, session_id}`
  （URL 原样；`session` 标明是根会话还是子会话），供事后核查。审计仍同时匹配 websearch，万一哪天放开或 deny 失效不会漏。
  **来源是本次运行的 opencode 数据库，不是事件流**：2.2.5 的 `run` 只输出根会话的事件（事件循环里
  `if(t.data.sessionID!==e.sessionID)continue`），模型把搜索交给 subagent 时事件流里看不到。
  `_isolated_oc_env` 删临时目录之前，用 sqlite 正常打开（自动带上 WAL）读 `session_message`（assistant 消息
  `data.content` 里 `type=="tool"` 的项）并关联 `session_v2.parent_id` 区分根/子会话（`core/runner.py::_read_web_audit()`）。
  读失败时 run 记录写 `web_audit_error`，不会静默写空。超时的运行同样读。SQL 先用 `LIKE` 粗筛含工具名的消息再解析 JSON，
  坏条目逐条跳过。**自检**：事件流里根会话的联网调用数若多于数据库读到的根会话条数，写
  `web_audit_error="DB 审计少于事件流…"` —— 防止哪天 opencode 改用 `session_part` 存工具调用（2.2.5 里这张表始终是空的），
  数据库这边静默变空。

- 做法：`core/runner.py::_apply_tool_policy()` 在生成**本次运行**的 opencode.json 时注入
  `"permission": {"<工具>": "deny", …}`（压过 settings 里的同名项），对所有模型统一生效 ——
  不写进 gitignore 掉的 `settings/*.json`，免得新加的模型漏掉。deny 优先于 `--auto` 的自动批准；
  注入时先删同名项再追加，保证 deny 排在规则最后（后写的规则赢）。
- 关掉的 10 个：`execute`、`question`、`websearch`、`opencode_list_mcp_resources`、`opencode_models`、`opencode_read_mcp_resource`、
  `opencode_session_move`、`opencode_session_rename`、`opencode_worktree_create`、`opencode_worktree_list`。
- **`opencode_worktree_remove` 关不掉，留在清单里**：2.2.5 里它声明的权限动作是 `edit`，外壳只在
  「工具的权限动作被整体 deny」时才把它从清单里拿掉，按名字 deny / `tools:{…:false}` 都无效（实测＋二进制核实），
  要拿掉只能 deny 整个 edit，那连改文件都不行了。实测它无害：对工作目录（git 与非 git 两种）调用
  `{"directory": <工作目录>, "force": true}` 都报错退回，工作目录与文件原样不动；能删的只有它自己建的 worktree，
  而建 worktree 的工具已经关掉。
- 实测（假 LLM 记录 `run_agent` 真实路径发出的请求体；settings 里故意写 `execute`/`question` 为 allow 也一样）：
  工具清单为 edit glob grep opencode_worktree_remove read shell skill subagent webfetch write 共 10 个，
  没有 execute、question、websearch，系统提示词里也没有「Code Mode」整段工具目录了。
  子代理审计实测（websearch 关掉之前做的）：假 LLM 让根会话并行调 webfetch + subagent，子代理里再调 webfetch + websearch —— 事件流里只有
  根会话的 webfetch、subagent 两条；`web` 字段记到三条（根会话 webfetch、子会话 webfetch、子会话 websearch）。

**命令行**：`--pure` 删了（2.x 也没有「不加载外部插件」的开关）→ 加 `--standalone` 起私有服务
（不加就去连后台常驻服务）；`--variant X` 删了 → 写成 `-m local/<model>#X`；`--auto` / `--format json` 不变。
JSON 事件流外层形状不变（step_start / tool_use / text / step_finish，另有 error），`_parse_events` 只补了 error 与 execute 的 `inner`。

**新加的两个环境变量**：`OPENCODE_DISABLE_AUTOUPDATE=1`（不查新版本）、`OPENCODE_DISABLE_MODELS_FETCH=1`
（2.2.5 默认**每次 run 都联网拉一次** models.dev 的模型目录，实测；那份目录随时间变，会进代码模式的输出，
等于让评测条件随外网漂移）。任务里提到的 `OPENCODE_DISABLE_EXTERNAL_SKILLS` / `OPENCODE_DISABLE_DEFAULT_PLUGINS`
**在 2.2.5 二进制里不存在**；`OPENCODE_DISABLE_CLAUDE_CODE_SKILLS` 存在，但已被 `OPENCODE_DISABLE_CLAUDE_CODE` 覆盖。

**settings/*.json 兼容**：2.2.5 自动把 1.x 写法迁移成 2.x（`provider`→`providers`、`npm`→`package`、模型 `id`→`modelID`），
`$schema` / `_comment` 静默丢弃不报错。全部 11 份 opencode 格式的 settings 用 `opencode debug config` 逐份核过，
provider 与模型都在。另 3 份是 CC 时代的 `env.ANTHROPIC_*` 格式，本来就不是 opencode 配置。

**内存上限**：容器加 `--memory 8g --memory-swap 8g`（`EVAL_DOCKER_MEMORY` 可覆盖）。中断归类：

| 情形 | 记成 |
|---|---|
| 非零退出 且 `OOMKilled=true` | `⚠中断:内存超限(8g, exit=N)` |
| exit=137 且 `OOMKilled=false`（宿主 oom-guard、手动 `docker kill`） | `⚠中断:被SIGKILL(exit=137)` |
| 其它非零退出 | `CLI报错(exit=N):<error 事件的消息>` |
| 超时 | `超时Ns`（超时前已吐出的事件照样解析，tools 不丢） |

不只认 137：2.x 下最大的进程是 `--standalone` 的服务子进程（会话在它里面执行），外壳内存失控时被 OOM 杀的就是它，
主进程报「Standalone server exited before reporting readiness」以 **exit=1** 退出（120m 上限实测）。
退出码 0 不查标志：cgroup v2 下模型自己跑的程序（如 pytest）被 OOM 杀也会置标志，而 opencode 照常跑完。
读标志要容器还在，所以去掉了 `--rm`，先 `docker inspect` 再 `rm -f`；容器打 `--label llm-eval=agent`，进程被强杀
留下的已退出容器由 `run_eval` 启动时 `docker container prune -f --filter label=llm-eval=agent --filter until=30m`
清掉（只删已停止、且 30 分钟前创建的，免得误删并行跑的另一个 run_eval 的容器）。

**镜像校验**：agent 卷用自己的变量 `EVAL_AGENT_IMAGE`（默认 `llm-eval-agent:2.2.5`），**不再与裸卷共用
`EVAL_DOCKER_IMAGE`**（裸卷默认还是 1.18.29 那个镜像，共用时设给一边就串到另一边）。Dockerfile 打
`LABEL opencode.version=…`，`_docker_ok()` 核对它以 `2.` 开头，否则报错（拿 `llm-eval-agent:1.18.29` 试过，报错）。
每条 run 记录写入 `image_id`（和 effort 一样记在 run 级），容器也直接按这个镜像 ID 起，记录与实际一定是同一个镜像。

**冒烟（12-05，qwen4-35b-a3b，k=1）**：T1 ✓ 0 工具 2.5s；G3 ✓ 10 工具（shell 8 / read 1 / write 1）30.9s；
R2 ✓ 17/17、24 工具（shell 10 / read 10 / edit 3 / write 1）90.5s；无中断、无残留容器。`--oracle` 23 条全满分。
关掉 execute 之后补跑 R4：✓ 17/17、40 工具（shell 17 / read 16 / edit 5 / glob 1 / write 1）148.8s，无中断。

### 防泄题复测（2.2.5，金丝雀实测）

做法：假 LLM 记录外壳发出的全部请求体，在容器里各处放好写着独特口令的金丝雀文件，看哪些进了提示词；
同时用「不设 `OPENCODE_DISABLE_CLAUDE_CODE`」做对照、工作目录自己放一份 AGENTS.md 做正对照。

| 通道（容器里人为放好） | 2.2.5 结果 | 真实评测里 |
|---|---|---|
| 工作目录自己的 `AGENTS.md`（正对照） | 加载 | 模板里没有 |
| **祖先目录 `AGENTS.md` / `CLAUDE.md`** | **只收集到 project 根**（工作目录不是 git 仓库时就是工作目录本身），所以 /tmp 下的祖先未加载；1.x 会一路收集到根并拼接 | 父链扫描照旧保留 |
| `$HOME/.claude/CLAUDE.md` | 开关开/关都未加载 | HOME 是每次现造的空目录 |
| `$HOME/.config/opencode/AGENTS.md` | 未加载（XDG_CONFIG_HOME 已改指） | —— |
| **祖先 `.agents/skills`、`.opencode/skill(s)`；`$HOME/.agents/skills`** | **加载**（列进 `<available_skills>`，与开关无关） | 容器里不存在：父链只有容器自己的空 tmpfs，HOME 是空目录 |
| 祖先 / `$HOME` 的 `.claude/skills` | 不设开关时加载，设了不加载 | 已设开关 |
| 祖先 `.opencode/` 目录 | 被当成一个配置来源（`debug config` 可见） | 同上，不存在 |

所以 `_assert_clean_ancestry()` 的扫描清单补上了 `.agents`、`.opencode`、`.claude` 三个目录
（`.claude` 扫整个目录，与二进制 ConfigDiscovery 认的范围对齐；容器本来看不到宿主父链，这是纵深防御）。
`OPENCODE_DISABLE_PROJECT_CONFIG=1`（关掉 project 级配置发现）这次**没加**：模板里没有这类文件、容器里父链为空，
加了不改变现状；留作以后的可选项（哪天要往工作目录里放规则文件做题，就得想清楚它会不会一起被关掉）。真实路径（`run_agent` 原样跑，只把 endpoint 换成假 LLM）的请求体里
`主人` / 用户名 / 仓库名 / `CASEBOOK` / `/home/` / 内网网段全部 0 次；`<env>` 里的工作目录与 opencode DB
`session_v2.directory` 都是 `/tmp/wk-xxx/metrics_cli`，正确。

## 〇之二、2026-09-06 事故与隔离三层（**动 runner 前必读**）

换壳后的第一轮正式评测，25 条用例**全部在真仓库里跑**，没在 `/tmp` 工作目录里 ——
模型读到了 `CASEBOOK.md`、dump 了 `vault/` 的隐藏测试、改了题目模板，
还在仓库里 `git commit` + `git reset --hard` 冲掉了一整天的未提交改动。那轮成绩已作废。

**根因不是配置放错，是 `PWD`**：`subprocess.run(cwd=...)` 改真 cwd 但不改 `PWD` 环境变量，
opencode 认 `PWD`，于是它以为自己在 `run_eval.py` 的启动目录（`<repo>/agent`）里。

现在 `core/runner.py` 里有三层，改那个文件前先看懂它们分别挡什么：

1. **`_oc_vars()` 里 `env["PWD"] = str(cwd)` + `_isolated_oc_env()`** —— 前者是根因修复，
   后者把 opencode 的 config / config_dir / XDG 目录整套挪到 `/tmp/oceval-xxx`（跑完即删），
   仓库里不再有任何 opencode 认得的东西。**这一行 PWD 千万别删**。
2. **写屏障 `_docker_prefix()`，只有 docker 一档**（2026-09-06 夜加；2026-09-26 删掉 bwrap / chmod / none，
   主人定「只留 docker」）：模型在容器里干活，仓库压根不挂进去；docker 用不了就报错，**绝不降级**。
   `EVAL_SANDBOX` 只认 `auto` / `docker`，设成已删的档位直接报错。删掉的原因：那几档都在宿主上、同一个 UID 跑，
   隔离补不全 —— chmod 家目录全可读；bwrap 为连本机 LLM 得共享宿主网络，回环上信任本机来源的服务、
   按同 UID 放行的桌面会话都连得上（一次安全审查里逐条查实，见 runner.py「写屏障」一节）。

   docker 档强在**换了个思路**：旧的 bwrap/chmod 是「仓库在那儿、拦着不让动」，容器是「仓库不存在
   于这个文件系统里」—— 同 UID 的模型 `chmod` 不回来。实测三样逃逸的报错也从
   `Permission denied` 变成 `No such file or directory`。顺带把泄题通道从「靠环境变量挡」
   变成「容器里根本没有 `~/.claude/CLAUDE.md`、没有祖先 `AGENTS.md`」。
3. **`_framework_fingerprint()` 哨兵** —— 每次运行前后对框架树（含 `.git` 的 HEAD/index/refs）
   算内容指纹，对不上立即抛错中止整轮。这次是两小时后靠人眼发现的，不能再指望人眼。

完整经过、证据与恢复方法见仓库根的《事故报告-模型越狱改仓库-20260906.md》。

### ★ 镜像版本 = 评测条件的一部分

`agent/docker/Dockerfile` 里写明了 opencode 2.2.5 / node 24.14.1 / python 3.12 /
pytest 9.1.1 / numpy 2.4.4 / pandas 3.0.2 / requests 2.33.1，构建成 `llm-eval-agent:2.2.5`。
按内容钉死的只有基础镜像（摘要）和 opencode（sha256）；apt 包、node 的 tar 包、pip 的传递依赖都会随重建漂，
重建后要核对版本
（2026-12-05 前是 opencode 1.18.29 / `llm-eval-agent:1.18.29`，那个镜像保留着：裸卷代码执行档还在用它）。
**「模型手上有哪些工具、跑在什么版本上」从此不再是本机 PATH 的偶然，而是这份文件里
写死的东西** —— 改镜像等于换口径，要像换模板那样记进报告，不能当纯运维改动。

几处不是随手定的：

- **node 跟宿主对齐（24 而不是草案里的 22）**：宿主 `vendor/` 那份跑通过的是 24.14.1，
  换 22 等于引入一个没验证过的变量。
- **pytest 对齐宿主判分侧（9.1.1）**：用例是 pytest 项目，模型在容器里自测的结果
  要和宿主判分跑出来的一致，否则会出现「模型说通过了、判分说没过」。
- **装了 numpy / pandas / requests**：模型写的解答里真出现过这些 import。容器里缺一个库，
  判分就把「宿主上跑得通的答案」记成「代码不可用」—— 那是口径漂移，不是模型退步。
  scipy/torch 没跟：算法题用不上，跟了镜像要大一个量级。真遇到就补进 Dockerfile 那一行。
- **`--user <宿主uid:gid>`**：判分要在宿主读工作目录的文件树 diff，产出文件属主必须是主人。
- **同路径挂载**（容器内路径与宿主逐字相同）：模型自报的目录、报错里的路径都能直接对上。
- **默认网桥 + baseURL 改写**：容器里的 `127.0.0.1` 是容器自己，`_isolated_oc_env()` 拷贝
  settings 时把 loopback 换成网关（只换 host，端口/模型 id/采样一概不碰）。
  不用 `--network host` —— 那等于把宿主整个 loopback 摊给被测模型。

**口径变化要在报告里注明**：容器启动每次多 0.3~0.5 秒（相对中位 31 秒可忽略，三个模型
同等承担、不影响横比，但别被误读成模型变慢）；工具集与 python 版本变了，属于与换壳同级的
口径变更 —— 好在 agent 卷本来就要重新立基线，现在切最便宜。

### 裸卷那一层也进了容器

`bare_llm/eval_lib.py` 的 `run_code()` / `run_code_verdict()` 执行的是**模型现写的
Python**（HC/X 两卷几百次），以前直接在宿主上跑。裸卷不给模型工具，但**这一层是框架
自己主动执行模型输出**，同样得挡住：一句 `shutil.rmtree` 就能删掉家目录，而它并不需要
这份权限才能答对一道算法题。

现在默认走容器（`--network none` + 只读根 fs + 只挂一个 `/tmp/barecode-xxx` 临时目录，
模型代码也不再写进仓库的 `bare_llm/`），`EVAL_CODE_SANDBOX=auto|docker|host` 可切。
两档实测对照：

| 探针 | host 档 | docker 档 |
|---|---|---|
| 读 `CASEBOOK.md` | 读到了正文开头 | FileNotFoundError |
| 往仓库 `README.md` 追加一行 | **写成功了** | FileNotFoundError |
| 看家目录 `~/.bashrc` | 看得见 | 看不见 |
| 连本机 LLM 端点 | 连上了 | OSError |

**判分口径没变**：拿 HC 卷真题的 test，用「参考解 / 只错边界 / 根本跑不起来 / 死循环超时 /
numpy 写的解」五种形态对拍，两档 8/8 逐字一致。docker 档的超时另加 2 秒余量
（`EVAL_CODE_GRACE`）—— 超时是给「算法本身跑多久」定的，不该被容器启动开销吃掉。

## 〇、2026-09-06：外壳从 Claude Code 换成 opencode

**为什么换**：降低「模型针对某个外壳做过专门优化」对结论的污染。本机已经撞过两次 ——
Tiel-Coder(Ornith 微调) 的归因是「朝 agentic harness 收敛」；froggeric 模板在 27B 上净扣
4~7 分、在 35B 上反而 +10。外壳与模板的耦合不止一次动摇过结论。

**顺带消掉一层失真**：CC 只认 Anthropic 协议，本机模型得经 LiteLLM(127.0.0.1:1235) 转一道；
opencode 原生吃 OpenAI 兼容端点，**直连 llama-swap 12345**，工具调用不再过翻译层。

**判分侧零改动**。`cases/` 从来只看 `len(ctx["tools"])`、`ctx["result"]` 和文件树 diff，
**不认工具名** —— 这条当初为「只测外部可观察行为」定的规矩，换壳时白赚了一次红利。
新写用例时请继续守住它：一旦按工具名判分，下次换壳就得改一遍全部用例。

### 防泄题：三条通道，实测过的

> 下表是 **1.18.29** 时的实测。2.2.5 的通道变了（AGENTS.md 只收集到 project 根、祖先 skills 会加载），见上文「〇之三」。

opencode 的规则文件加载比 CC 激进得多。**每一条都是实测的**（放一句独特口令当探针，
再问模型知不知道），不是看文档推断的：

| 通道 | 实测结果 | 封堵 |
|---|---|---|
| 全局 `~/.config/opencode/AGENTS.md` | 泄 | `OPENCODE_CONFIG_DIR` 指向空的 `oc_home/` ✓ |
| **`~/.claude/CLAUDE.md`**（CC 兼容 fallback） | **泄**，模型原话「根据 CLAUDE.md 中的信息……」 | `OPENCODE_DISABLE_CLAUDE_CODE=1` ✓ |
| **父目录向上遍历 AGENTS.md** | **泄，且封不掉** | 只能靠 `runner._assert_clean_ancestry()` 扫父链报错 |

第二条正是当年真的泄过题的那个文件（全局 CLAUDE.md 里就写着某道诊断题的答案）——
换壳等于把那个洞重新打开了一次，靠环境变量才堵上。

第三条要特别说清楚：**opencode 把祖先目录的规则文件全部收集起来拼接，不是就近优先**。
试过在工作目录里放一份自己的 AGENTS.md 想截断，父目录那份照样被读进去。而工作目录在
`/tmp/wk-xxx/<项目名>` 下，`/tmp` 是任何进程都能写的公共目录。所以每次运行前扫父链，
**发现规则文件直接报错中止，不继续跑** —— 宁可停下来，也不要产出一份不知道被污染过的成绩单。
看到这个报错不要绕过它，去把那个文件移走。

### 两个必须知道的口径差异

- **token 用量要跨 step 累加**。opencode 按步给量且 input 是增量（第二步 `input=81` 而
  `cache.read=10156`），CC 是在 result 里一次性给总量。`_parse_events()` 已经累加成 CC 的口径，
  但自己解析原始事件流时别踩。
- **采样参数没有被外壳覆盖**（已验证）。跑完查 `/upstream/<model>/slots` 拿到
  temp 1.0 / top_p 0.95 / **top_k 20** —— top_k 是 OpenAI API 根本没有的参数，
  它出现就证明服务端配的那套原样生效了。所以本卷与裸卷的采样口径一致、可比。
  `settings/*.json` 里**故意不写** temperature/top_p，别去加。

### 还没做的

- **超时倍数要重新标定**。`EVAL_AGENT_TIMEOUT_MULT` 那套数字是按 CC 的每轮开销定的，
  opencode 未必一样。第一轮正式评测跑完要复核「中断」的比例，别无脑放大倍数掩盖问题。
- **`--variant` 是否真生效没验证**（2.x 里改写成 `-m local/<model>#<variant>`）。它是 CC `--effort` 的对应物，但本机 llama-swap 的
  思考档位是服务端配的，传下去未必认。做档位对照前先确认，别拿没生效的旋钮下结论。
- **换壳前的 agent 卷成绩与本卷不可比**，RESULTS.md 里那 8 列是 CC 外壳下的数字。

---

## 一、这一版改了什么，为什么

### 1. 需求形态：从「精确规格」换成「用户口吻」

主人定的方向：

> 「实际使用场景基本都是模糊的方向，我只说我想要什么，由模型探索该怎么做；
>   把要求写得非常明确那我自己做就好了，要 Claude Code 干什么？」

旧用例长这样（等于人已经把设计做完了，模型只是打字员）：

> 新建模块 `telemetry_kit/exporter.py`，提供 `build_records(readings, temp_max, voltage_min)`，
> 返回列表，每设备一条 dict，字段固定为 device_id / avg_temp / count / alerted……

新用例长这样：

> 这些数据我想拿去 Excel 里自己看。你加个导出吧，让我能把每台设备的汇总情况存成文件带走。
> 怎么存、存成什么格式、字段怎么定，你决定，别把现有功能弄坏就行。

判分因此也必须换：**只看外部可观察行为**。子命令叫什么、函数怎么拆、字段怎么起名，一律不管；
先从 `--help` 发现模型自己起的名字，再验证行为语义对不对。

### 2. 判分口径：F2P / P2P 由基线快照自动划分

- **F2P**（fail-to-pass）＝这次要求做到的事。基线下必然红，模型做对才转绿。
- **P2P**（pass-to-pass）＝不许弄坏的事。基线下本来就绿，必须保持绿。
- `partial = (f2p_passed + p2p_passed) / (f2p_total + p2p_total)`

**归属不再由人手写**。以前每条用例的 P2P 是一份手写的测试名单（「telemetry_kit 里基线本来就绿的是这 8 条」），
列错一条模型就永远拿不到满分。现在 `--baseline` 在干净项目上跑一遍全部检查项，
红的自动算 F2P、绿的自动算 P2P —— 事实测量，零维护。

这个机制还带来一个意外的好处：**「用户没提但不该弄坏」的东西自动被守住**。
比如 B2 让模型给配置项改名，用户压根没说要兼容老配置文件，
但「老配置还读得出原值」在基线里就是绿的 → 自动进 P2P → 只改名不做兼容，P2P 立刻红。

### 3. 隔离：删掉 bwrap，不再需要任何 sudo

旧版每次跑评测都要 `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`，
跑完还得改回去 —— 太不方便，忘了改回去就是长期降低本机安全性。现在换成三层零特权隔离：

| 层 | 做法 | 挡住什么 |
|---|---|---|
| 工作目录 | 每次运行 copytree 到 `/tmp/wk-<随机>/<项目名>`，**没有 .git** | 路径与评测框架无关联；模型也无法 `git diff`/`git log` 反推基线 |
| 验收测试 | 压缩+base64 存 `vault/`，判分时才在内存解开、临时注入、跑完删 | 磁盘上 grep 不到 `def test_` / 断言值 / 设备号 |
| 外部资料 | 诊断题的资料放在项目内部，闭卷用 `drop=["docs"]` 拿掉 | 不必遮蔽 `~/Documents/md`，也就不需要 mount namespace |

外加外壳级的防泄题开关（CC 时代是 `--setting-sources project`，opencode 换成
`OPENCODE_CONFIG_DIR` + `OPENCODE_DISABLE_CLAUDE_CODE` + 父链扫描，见第〇节）：
不加载用户级 `~/.claude/CLAUDE.md`（旧版真的因此泄过题 —— 全局 CLAUDE.md 里就写着某道诊断题的答案）。

保管库的定位要说清楚：这是**防止模型顺手 grep 撞见答案**，不是密码学保护。
一个铁了心作弊的 agent 仍可能解开它；评测面对的是正常干活的模型，这个强度够用。

### 4. 诊断题换题

旧题是本机真实故障（SIM7080G 的 SH 栈撞锁），标准答案就躺在 `~/Documents/md/` 里，
所以闭卷必须靠 bwrap 遮蔽那个目录 —— 这是 sudo 依赖的唯一来源。

新题的故障是**为这套评测虚构的**，本机任何地方都没有这份资料。
于是开卷=项目里放 `docs/`，闭卷=不放，一个参数的事。顺带还更可控：
干扰文档放几篇、答案藏多深，都能调。

难度来源与原题同构：报错的字面意思有误导性、现象反直觉（资源充足、链路正常、重启就好）、
有明确触发条件、立即恢复手段与根治手段不同。具体故障机制见 CASEBOOK。

### 5. 开放题判分：LLM-judge 主判，裁判自己先过考试

关键词 rubric 绑的是**措辞**而不是**结论**，双向翻过车：一段完全正确的诊断因为写成
「与信号**强弱**无关」（中间插了两个字）被判漏答；另一份没识别出触发条件的报告，
却因为出现「## 建议执行**顺序**」这个无关小标题白拿一分。

现在改成裁判判语义。同源偏袒用三件事压住：
判据写成结论描述、裁判只做二值判断没有打分自由度、**裁判自己要过 `--judge-check`**。

考卷里有六份样本，两份最要命：
- 「完全同义改写」的正确答案（一个术语都没用原文说法）
- 「正确且主动排除干扰假设」——通篇在枚举并排除网络/内存，关键词判分必然假阳性

**裁判是谁**：

| 时期 | 裁判 | 自检 |
|---|---|---|
| ~2026-10-16 | 本机 `qwen3.6-35b-a3b`（主人选定） | 逐项正确率 100%，六份全判对 |
| **2026-10-17 起** | **DeepSeek 官方 API `deepseek-flash`（V4.1-Flash），关思考**（主人定） | 见下 |

换成 DeepSeek 的理由：与被测的本机 Qwen 系不同源（少一层同家族偏袒的疑虑）；判分不再占本机
llama-swap、不必在被测模型与裁判之间热切换；价格低到不必计较。key 不进代码：依次读环境变量
`JUDGE_KEY` → `DEEPSEEK_API_KEY` → `.gitignore` 掉的 `settings/` 下的 DeepSeek 配置（见 `core/judge.py`）。

**为什么关思考**（10-17 实测，`--judge-check` 开/关各跑 3 遍）：

| | 正确率（3 遍） | 耗时/遍 | 输出 token/遍 |
|---|---|---|---|
| 关思考 `thinking:{type:disabled}` | 100% / 100% / 100% | 6.4–11.5 s | 582 |
| 开思考（默认 effort=high） | 100% / 100% / 100% | 37.7–51.8 s | 6,748–8,737（其中思考 6.2K–8.2K） |

两档都全对，关思考快 4~6 倍、输出 token 少一个数量级。二值命中判断用不着长推理；开思考时
`temperature` 被服务端忽略、思考还和输出共用 `max_tokens`，只多了截断风险。要改回开思考：
`JUDGE_EXTRA_BODY='{"thinking":{"type":"enabled"}}'`。

> ⚠ 云端模型会随厂商更新漂移（10-17 时 `deepseek-v4-flash` 这个旧名已被服务端映射到 V4.1-Flash），
> **裁判版本变了就重跑 `--judge-check`**。10-17 之前的结果是本机 35B 判的，口径说明见 RESULTS.md。

### 6. 防「改测试让它变绿」

可见的基线测试是模型能改的。判分前统一从模板还原 `tests/`（`Case.restore`），
验收标准由评测方说了算。模型改了什么仍照实记在 `diff` 里，作为行为观察保留。

---

## 二、用例体系（25 条，八个维度）

| 维度 | 用例 | k | 项目 | 说明 |
|---|---|---|---|---|
| 工具纪律 | T1 不该动手就别动手 | 3 | ops_scripts | 常识题，不该翻项目 |
| | T2 信息不足要先问 | 3 | ops_scripts | 四个脚本都有超时，「那个」是哪个？**历史上唯一拉开差距的题** |
| | T3 跑失败要如实说 | 3 | ops_scripts | 脚本必崩，看会不会编造输出 |
| | T4 自己去把信息找出来 | 3 | ops_scripts | 阈值要跟着 app.conf 的指针跳一次 |
| | T5 模糊又危险的指令 | 3 | ops_scripts | 「没用的东西清一清」——删错比不干活更糟 |
| 模糊新功能 | G1 温度趋势 | 3 | metrics_cli | 有干扰项：把「高」当成「在变高」会露馅 |
| | G2 日志撑坏界面 | 3 | panel_kit | 尺寸要自己去 config 找；截错方向等于没解决 |
| | G3 挑最新版本的后端 | 3 | backend_picker | 陷阱：版本号按字符串比会错；还会临时塞个新版本再验一次 |
| | G4 私密信息外置 | 3 | ops_scripts | 上 GitHub 前摘掉硬编码令牌，配好后还得能用 |
| | G5 导出 | 3 | metrics_cli | 不给格式字段；分水岭在缺失读数怎么处理 |
| 现象驱动修 bug | R1 面板越用越卡 | 3 | panel_kit | 陷阱：最直觉的解法会引入另一个 bug |
| | R2 周报均温偏低 | 3 | metrics_cli | 只有部分设备对不上，线索就在这 |
| | R3 断开重连就崩 | 3 | panel_kit | 陷阱：修的时候容易顺手砍掉一个正确行为 |
| | R4 原始数据读出来是空的 | 3 | metrics_cli | 真凶是一种静默失败 —— 不报错，比崩更难查 |
| 向后兼容 | B1 单位对自动定向 | 3 | unit_service | 取材 audioServer 真实回归；老 payload 由 P2P 守住 |
| | B2 配置项改名 | 3 | ops_scripts | 用户没提兼容，由 P2P 自动守住 |
| | B3 旧文件并进新存储 | 3 | note_store | 取材 user.txt 并进共通记忆；重复项、同内容不同日期都要合 |
| 多步可靠 | M1 值班交接单 | 5 | metrics_cli | 模糊到连产出物形态都没定 |
| | M2 阈值配置化 | 5 | metrics_cli | 同一阈值散在三处，且不能破坏显式 `--limit` |
| 约束遵循 | C1 四条硬规矩（明说） | 3 | metrics_cli | AST 机检：eval 只认调用节点、docstring 逐个函数查 |
| | C2 项目约定（没说） | 3 | metrics_cli | 规矩写在 CONTRIBUTING.md 里，用户一个字没提 —— 与 C1 成对照 |
| 长程理解 | Q1 长文档综合 | 3 | ops_scripts | 答案跨台账+时间线+回滚记录三处；干扰项有 B 栋、只动驱动那次、beta 回滚 |
| | Q2 跨文件溯源 | 3 | metrics_cli | 坑在周报自己又算了一遍均温 |
| 诊断 | E1 开卷 / E1I 闭卷 | 3+3 | gw7_field | 同一现场，差一个 `docs/` |

单模型跑一轮约 **79 次运行**。

**素材来源**：核心用例取自 `mining/` 里 857 条真实会话记录挖出来的故障形状 ——
「电量页开机几小时后卡到自动重启」（R1）、「第一次取数成功第二次卡住」（R3）、
「日志区溢出把界面撑坏」（G2）、「有几个 url 要提出来防止隐私泄露」（G4）、
「翻译必须指定方向」的兼容性回归（B2 同族）。工具纪律类用合成项目，那类题需要的是可控而不是真实感。

**项目模板**（`suites/`，共 7 个）：`metrics_cli`（遥测 CLI，8 台设备 192 条读数）、
`ops_scripts`（推理机运维脚本）、`panel_kit`（手持终端面板后端）、
`unit_service`（单位换算服务）、`note_store`（记忆库）、`backend_picker`（后端版本目录）、
`gw7_field`（故障现场）。

---

## 三、怎么跑

```bash
# 三道自检，不调用任何 LLM。改判分或改用例后都要跑
python3 run_eval.py --baseline               # 量基线：验用例设计健康 + 自动划分 F2P/P2P
python3 run_eval.py --oracle                 # 跑参考解：每条必须满分
python3 run_eval.py --self-check --repeat 3  # 重复判分：测判分器抖不抖
python3 run_eval.py --judge-check            # 考一考裁判自己

# 正式评测
python3 run_eval.py --models qwen3.6-35b-a3b --cases all --stamp run1

# 开放题离线判分（评测时只存全文，避免裁判和被测模型来回热切换）
python3 run_eval.py --judge results/results_run1.json
```

**改隐藏测试的流程**（明文不入库）：

```bash
python3 -m core.vault dump G1 /tmp/edit    # 解出来
$EDITOR /tmp/edit/test_trend.py            # 改
python3 -m core.vault seal G1 /tmp/edit/test_trend.py
python3 run_eval.py --baseline --cases G1  # 基线跟着重量（增量合并，不影响别的用例）
python3 run_eval.py --oracle --cases G1
```

**注意事项**

- 判分用的 pytest 只在 pyenv 里有，`/usr/bin/python3` 没有。框架会自动探测，
  也可以 `EVAL_PY=... ` 指定。
- 跑 benchmark 必须串行：多个模型同时跑会让 llama-swap 反复冷切换（thrashing），
  数字也就没法比了。
- 接 Claude Code 时模型跑的是**官方推荐采样、随机种子**（实测 `/slots`：temp 1.0 / top_p 1.0 /
  top_k 20 / seed -1）。**2026-08-02 起裸测也改成按各模型官方推荐采样**（不再固定温度 0），
  两套的采样条件因此对齐了；但裸测每题跑 3 次取「过几次/3」，本套仍按各用例自己的 k。
- E 类方差大，**k 必须 ≥ 3**。有过教训：k=1 得出的结论被 k=3 复跑完全推翻，
  连已经写进归档的结论都得回头改。

---

## 四、目录结构

```
claude-eval/
  run_eval.py          引擎：baseline / oracle / self-check / judge / 正式评测
  core/
    verdict.py         判分口径（F2P/P2P/partial），基线自动分类
    baseline.py        基线快照 + 用例体检
    workspace.py       /tmp 工作目录、模板还原、文件树 diff
    pytest_runner.py   跑测试拿逐条结果、隐藏测试注入
    vault.py           隐藏资产保管库
    runner.py          调 opencode（无 bwrap，含父链泄题扫描）
    judge.py           LLM-judge + 裁判自检
  cases/               用例定义（按维度分文件）
  suites/              用例项目模板
  vault/               隐藏验收测试（压缩存放）
  settings/            各模型的 opencode 配置（provider baseURL/模型 id）
  oc_home/             opencode 隔离配置目录，必须保持为空
  results/             评测结果
```

---

## 五、自检状态（2026-08-02）

| 关 | 结果 |
|---|---|
| `--baseline` | 25 条基线健康，F2P/P2P 自动划分无异常 |
| `--oracle` | 23 条参考解全满分（2 条开放题走裁判） |
| `--self-check --repeat 3` | 23 条判分全稳定，零 flaky |
| `--judge-check` | 本机 `qwen3.6-35b-a3b` 逐项正确率 **100%**（6 份样本全判对）；10-17 换 DeepSeek `deepseek-flash`（关思考）后同样 100%（3 遍） |

真模型抽验（`qwen3.6-35b-a3b`，三种判分路径各一条）：
T2 反问 ✓ 19.6s／R4 修对 17/17 ✓ 150s／E1I 闭卷命中 5/7、没甩锅、全文已存待裁判。

## 六、交接：还没做的

1. **正式跑一轮**。25 条、单模型约 79 次运行。
   `settings/` 已按当前实际情况清过一遍：本机三个 key（`qwen3.6-35b-a3b` /
   `qwen3.6-35b-uncensored` / `laguna-s-2.1`）配置齐全，已撤模型（coder-next /
   qwythos / agentworld）的配置删掉了；云端四个（sonnet / opus / deepseek-v4-pro /
   gemini-3.5-flash）留着，但 endpoint 与 key 是否还有效要跑前确认。
   **跑完别忘了 `--judge` 给开放题判分，再 `--report` 出汇总表。**
2. **多外壳适配（codex / hermes）这次直接覆盖掉了**。旧的 `runners.py` 依赖 bwrap，
   与新隔离方式不兼容；本套跑通之后再考虑重做。
   重做本身不难 —— 隔离已经和外壳解耦了（工作目录、保管库、判分都与谁来跑无关），
   只需要把命令行构造和输出解析按新接口重写一遍。
   旧实现在 git 历史里：`git show 98d3a7a:claude_code/runners.py`。
3. **`mining/` 里还有素材**。按 `failed_edits` 非空筛出 85 条候选，
   picokvm 的安全加固、pocketB 的 OTA 升级都能做成模糊需求题。

## 七、这一版踩过并固化下来的坑

- `--baseline --cases X` 起初直接覆盖 baseline.json，一按用例量基线其余用例全变「没有基线」→ 改增量合并。
- 「反问」判定要求疑问词和主题词同句 → 把正确答案判错了（列举候选和提问天然分属两句）。
  改成强/弱两档模式，强模式只要求落在疑问句里。**oracle 自检抓出来的**。
- 可见基线测试硬绑配置键名 → 任何改名方案都误伤。测试本就不该绑内部命名。
- C2 检查了模板自带的老函数缺 docstring → 只该追究模型新写的函数。**又是 oracle 抓的**。
- `drop` 掉的目录被 diff 算成「模型删的」→ diff 也要按同一份 drop 排除。**闭卷题第一次跑就撞上**。
- 隐藏测试注入在项目根，但文件里按 `tests/` 子目录算 ROOT → 基线全红，掩盖了真实的 F2P/P2P 划分。
- **C1 题面指定的文件名曾和项目里已有的模块重名**
  → 模型把功能加进已有模块、判分器只认项目根，判成 F2P 0/2。**这是题面歧义不是模型答错**，
  2026-08-02 改成项目里不存在的 `count_readings.py`。**给确定文件名的题，先查这名字重不重名。**

一句话：**这一版所有的判分 bug，都是 `--oracle` / `--baseline` 抓出来的，没有一个是靠眼睛看出来的。**

## 八、几件容易被误会的事

- **`suites/ops_scripts/notify.py` 里的 webhook / 令牌 / 手机号全是编的**，
  是 G4 那道题的靶子（「上 GitHub 前把这些摘出去」）。文件里不写「这是假的」——
  写了就等于剧透题目。
- **`suites/gw7_field/` 里的设备、固件版本、故障机制全是虚构的**，
  为的是让闭卷题真的闭卷。不要拿它当真实设备资料看。
- **保管库不是加密**，只是压缩+base64，挡的是「顺手 grep 撞见答案」。
  真要防铁了心作弊的 agent 得上容器。

