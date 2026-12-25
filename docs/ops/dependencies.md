# 八包依赖与平台约束

直接依赖由各包的 `pyproject.toml` 声明。根目录 [pyproject.toml](../../pyproject.toml) 的 `package_order` 规定八个本地包的安装顺序，`dependency-groups.build` 补充构建工具。项目使用 Python 3.12 和 3.13，支持的组合见下表。

| 运行平台 | Python | 第三方依赖约束 |
| --- | --- | --- |
| macOS 14 及以上，Apple Silicon | 3.13 | [aarch64-apple-darwin-3.13.txt](../../requirements/constraints/aarch64-apple-darwin-3.13.txt) |
| Linux x86_64，glibc 2.35 及以上 | 3.12 | [x86_64-manylinux_2_35-3.12.txt](../../requirements/constraints/x86_64-manylinux_2_35-3.12.txt) |
| Linux x86_64，glibc 2.35 及以上 | 3.13 | [x86_64-manylinux_2_35-3.13.txt](../../requirements/constraints/x86_64-manylinux_2_35-3.13.txt) |

## 选择安装范围

| 生成文件 | 来源与用途 |
| --- | --- |
| [standard.in](../../requirements/standard.in) | 汇总八包的外部运行依赖。默认不启用额外功能。 |
| [local.txt](../../requirements/local.txt) | 按安装顺序列出本地源码目录。请从仓库根目录运行 pip。 |
| [build.in](../../requirements/build.in) | 合并各包的 `build-system.requires` 和根目录的构建工具，支持 wheel、sdist 和旧式源码分发包。 |
| [test.in](../../requirements/test.in) | 汇总各包的 `test` 依赖。金融服务包沿用 `dev` 组。与标准运行依赖一起使用。 |
| [AKShare 兼容导出](../../packages/akshare-mcp/requirements.txt) | 供原有包目录的安装命令读取。路径相对 `packages/akshare-mcp`，每次从包清单重新生成。 |

完整项目通过金融服务包安装 `efinance==0.5.8`。单独安装 AKShare 包时，`efinance` 与 `baostock` 仍由 `legacy` 额外功能选择。浏览器、并行计算和实验追踪等可选组不在标准约束的覆盖范围内。启用额外功能时需另行解析并验证其依赖。

## 检查与安装

已有开发解释器只用于读源码和执行检查。安装前请按[项目内存储约定](project-local-state.md)准备项目私有的 Conda prefix。以下命令假设全新的目标 prefix 为 `.aiask-local/envs/validation`，并且已有 pip。根据上表选择目标文件。示例采用 Apple Silicon 的 Python 3.13。

```bash
set -eu
export AIASK_PROJECT_ROOT="$PWD"
export AIASK_FACTORY_PYTHON="$PWD/.aiask-local/envs/validation/bin/python"
. scripts/project_runtime.sh
unset PYTHONPATH
export HOME="$PWD/.aiask-local/home"
export PIP_DISABLE_PIP_VERSION_CHECK=1
mkdir -p "$HOME" "$TMPDIR"
PY="$AIASK_FACTORY_PYTHON"
C=requirements/constraints/aarch64-apple-darwin-3.13.txt
"$PY" -m pip install -c "$C" -r requirements/build.in
"$PY" -B scripts/dependencies/profiles.py check
test "$("$PY" -B scripts/dependencies/profiles.py target)" = "$C"
"$PY" -m pip install --no-build-isolation -c "$C" \
  -r requirements/standard.in -r requirements/local.txt -r requirements/test.in
"$PY" -m pip check
"$PY" -B scripts/dependencies/profiles.py check --installed
```

生产安装可省略 `-r requirements/test.in`。最后一条 `check --installed` 会核对八个本地包和全部构建、运行及测试版本，仅用于完整验证环境。普通 `check` 在离线状态下检查本地包关系、直接依赖导出、AKShare 版本、平台约束和摘要。

[持续集成](../../.github/workflows/tests.yml) 在两种 Linux Python 版本上安装全部八个包，先检查已安装版本和依赖一致性，再分别运行根回归和八个包的独立回归。根任务还构建当前代码图，校验金融技能和安装态 CLI、MCP 契约，再检查脚本清单、[源码结构](../development/structure-checks.md)、全仓收集与两种导入顺序。约束文件记录允许安装的确切版本，文件头的 SHA-256 覆盖目标、输入和版本清单。发布时还需校验 wheel 文件自身的 SHA-256。

## 维护与复核

分发版升级时，AKShare、金融 MCP 服务和技能包的版本常量必须与各自的发行版本一致。依赖检查直接解析声明，无需加载这些服务。HTTP 接口版本、MCP 传输协议和各技能的协议版本单独维护。复核安装结果见[离线验收](../development/refactor-acceptance.md)。

维护命令需要 `packaging`，已包含在构建配置中。默认检查和导出均可离线运行。只有显式执行 `resolve` 才调用 `uv pip compile`。该步骤按平台分别访问软件包索引，某些源码包可能调用构建后端。解析使用项目内的临时目录和缓存，禁用 Python 自动下载。

```bash
"$PY" -B scripts/dependencies/profiles.py export
"$PY" -B scripts/dependencies/profiles.py check
"$PY" -B scripts/dependencies/profiles.py resolve
```

`resolve` 在现有约束下重新解析，发现版本清单不一致就退出。调整了直接依赖、需要重新选版时，先运行 `export`，再执行 `resolve --upgrade` 和 `check`。只有三个目标都能解析才会更新约束。提交前检查所有差异并完成项目内安装验证。

本次基线采用 uv 0.9.9 对三个目标分别解析运行依赖，再按各自的约束解析新增的直接依赖、构建和测试工具。Starlette 1.0.1 的测试客户端使用 `httpx<0.29`，三个目标均选择 0.28.1。各目标共有 97 个第三方版本，已对照发布元数据检查依赖、Python 版本和可用的分发文件。以 macOS 14 arm64 与 Linux glibc 2.35 的 CPython 标签核对时，95 个版本有兼容 wheel。`pytdx==1.72` 和 `jsonpath==0.82.2` 只提供源码分发，离线交付需先准备这两个 wheel。平台解析和文件检查不能替代在目标系统上实际安装运行。

## 旧文件

原根目录锁记录了已经移除的桌面服务，见[根锁说明](../archive/dependencies/README.md)。五个旧包锁、AKShare 手写清单和旧导出锁已保留原始字节，见[归档校验清单](../archive/dependencies/packages-20261222.sha256)。这些历史文件不参与安装。可在仓库根目录执行下列命令核对归档。

```bash
shasum -a 256 -c docs/archive/dependencies/packages-20261222.sha256
```
