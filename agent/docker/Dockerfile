# 评测容器：被测模型在这里面干活。
#
# 为什么要有它（2026-09-06 事故之后）：chmod / bwrap 两档写屏障都是「仓库在那儿、
# 但拦着不让动」。容器换了个思路 —— **仓库压根不存在于这个文件系统里**，
# 同 UID 的模型 chmod 不回来，也读不到答案册。顺带把泄题通道从「靠环境变量挡」
# 变成「宿主的 ~/.claude/CLAUDE.md、祖先 AGENTS.md 在容器里根本不存在」。
#
# ★ 镜像内容＝评测条件的一部分：模型手上有哪些工具、python/node 是什么版本，
#   从「本机 PATH 的偶然」变成这份 Dockerfile 里写明的东西。改版本＝换口径，
#   要像换模板一样当作一次口径变更记进报告。
#   ⚠ 「写明」不等于「逐字节钉死」：按内容钉死的只有基础镜像（摘要）和 opencode（sha256）。
#   apt 装的包（git/ripgrep…）取 build 当时 Debian 源里的版本，node 的 tar 包没校验摘要，
#   pip 只钉了顶层包、传递依赖会漂 —— 重建后要核对版本，别默认和上次一样。
# 基础镜像按摘要钉死：只写 tag 时每次 build 拿到的是当时最新的 3.12-slim。
# 1.18.29 那版镜像就是这样漂的（里面是 Python 3.12.14 / Debian 13.6），
# 2.2.5 这版 build 时拿到的是 3.12.16 / Debian 13.8 —— 以后重建要拿到同一份，就钉在这里。
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# node 跟最初在宿主上跑通评测的那个版本对齐（v24.14.1）。
ARG NODE_VERSION=24.14.1
# opencode 版本（按 sha256 钉内容）：外壳版本变了，agent 卷的成绩就不可横比。
# 2026-12-05 从 1.18.29 升到 2.2.5（口径变更，原因见 agent/DESIGN.md「外壳升级 1.18.29 → 2.2.5」）。
# 2.x 不再发 npm 包（npm 上的 opencode-ai 停在 1.19.x），改从 GitHub release 下官方 linux-arm64 二进制，
# 用 sha256 钉死内容 —— 版本号会被重新打 tag，摘要不会。
ARG OPENCODE_VERSION=2.2.5
ARG OPENCODE_SHA256=5a528f42caf576c6cdece6a191eb273d3db54effa5518e0402684d8f8026aeb6
# pytest 对齐宿主判分侧（pyenv 3.12.11 + pytest 9.1.1）：模型在容器里自测的结果
# 与宿主判分跑出来的结果口径一致，免得「模型说通过了、判分说没过」。
ARG PYTEST_VERSION=9.1.1
ARG NUMPY_VERSION=2.4.4
ARG PANDAS_VERSION=3.0.2
ARG REQUESTS_VERSION=2.33.1

# 模型干活要用的基本工具。ripgrep 是 opencode 内置 grep 工具的后端，缺了它搜不动。
RUN apt-get update && apt-get install -y --no-install-recommends \
        git ripgrep curl ca-certificates xz-utils procps less \
    && rm -rf /var/lib/apt/lists/*

# node 官方 arm64 二进制（本机是 DGX Spark / aarch64）
RUN set -eux; \
    curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-arm64.tar.xz" \
      | tar -xJ -C /usr/local --strip-components=1; \
    node --version

# 除 pytest 外这几个是给**裸卷代码执行档**用的（run_code / run_code_verdict 也进容器跑）。
# 模型写的解答里真的出现过 numpy/pandas —— 容器里缺一个库，判分就会把「宿主上跑得通的
# 答案」记成「代码不可用」，那是口径漂移，不是模型退步。版本对齐宿主 pyenv 3.12.11。
# scipy/torch 这类没跟：算法题用不上，跟了镜像要大一个量级。真遇到就补进这一行。
RUN pip install --no-cache-dir \
        "pytest==${PYTEST_VERSION}" \
        "numpy==${NUMPY_VERSION}" \
        "pandas==${PANDAS_VERSION}" \
        "requests==${REQUESTS_VERSION}"

# opencode 装在镜像里，**不挂宿主的二进制**：外壳版本是镜像内容的一部分，不能随宿主日常版漂移。
# 2.x 是 bun 编译的单文件（只依赖 glibc ≥ 2.17），不再需要 npm；node 仍保留，因为它是模型手上的
# 运行时之一，拿掉等于又换一项评测条件。下载限速 10M：大文件满速下载曾把家里路由器拖挂。
RUN set -eux; \
    curl -fsSL --limit-rate 10M -o /tmp/oc.tar.gz \
      "https://github.com/anomalyco/opencode/releases/download/v${OPENCODE_VERSION}/opencode-linux-arm64.tar.gz"; \
    echo "${OPENCODE_SHA256}  /tmp/oc.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/oc.tar.gz -C /usr/local/bin opencode; \
    rm /tmp/oc.tar.gz; \
    chmod 755 /usr/local/bin/opencode; \
    test "$(opencode --version)" = "opencode v${OPENCODE_VERSION}"
# runner.py 的 _docker_ok() 读这个 label 核对外壳大版本（命令行按 2.x 写，拿错镜像直接报错）
LABEL opencode.version=${OPENCODE_VERSION}

# 容器以 --user <宿主uid>:<宿主gid> 跑（产出文件属主必须是主人，宿主判分要读文件树 diff），
# 这个 uid 在镜像的 /etc/passwd 里没有条目，git 会因为「查不到当前用户」直接罢工。
# 给一份全局 gitconfig 兜底：用例里模型要 git commit 时不至于卡在这种环境细节上。
COPY gitconfig /etc/gitconfig
RUN git config --system --list

# 默认不进 shell：runner.py 每次显式给完整命令。
CMD ["opencode", "--version"]
