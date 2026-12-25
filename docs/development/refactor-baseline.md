# 结构重构基线

基准提交为 `20c852e93698aeec09ee1ac2d2abc7c26aad54e7`。在原项目的 `.aiask-local/releases/deep-20c852e/` 留存以下离线复核资料。这些资料不随仓库分发。

| 核对内容 | 证据 |
| --- | --- |
| 旧版本及依赖 | source.tar.gz、commit、wheels/、requirements/、packages.json、SHA256SUMS |
| 研究标识与来源 | research.json，425 个执行文件。复核时使用原环境，禁止覆写旧记录 |
| 目录、依赖与入口 | audit/、metrics.json、script-references.csv、cli.json |
| 根测试及逐包测试 | root-git.log 记录收集和导入顺序，完整结果见 reg.log、by-package.log。根收集 4614，4591 通过、23 跳过、40 警告 |
| 安装交付 | clean2.log、git-installed.json、surface.json、skill-factory.log |
| 运行路径 | route-audit.log、supervisor-preview.log、shadow-probe.log |
| 已复现的失败 | repro.patch 和 red.log，覆盖影子回归、就绪命令、PID 目录及宿主装配 |

根据安装态 stdio 握手后分页枚举的工具清单生成 `scripts/testing/mcp_contract.json`。两个数据服务应使用同一份 144 项契约。另有工厂 6 项、东方财富 8 项、QMT 4 项、通达信 6 项及同花顺 4 项。每项保留完整输入结构。HTTP 比较包含 5 个已退役桌面端路径的响应，合计 175 对方法与路径。

在外层项目目录用 `(cd .aiask-local/releases/deep-20c852e && shasum -a 256 -c SHA256SUMS)` 复核 46 个条目。源码归档有 `AIASK/` 前缀；移除此层后，2407 个文件与 Git 归档内容一致。八包 1209 个 Python 源文件共 405489 行，模块图见 metrics.json 的 edges。脚本引用清单为候选调用点，含历史文档与同名符号，并非全部运行依赖。

复核环境为外层项目 `.aiask-local/envs/cleanup-git1/`（Python 3.13.15）。隔离模式下复核的旧研究标识为 `8de798233e7c5302971346db40015328761367e3ca6e49ebc1e660b9fe6f426f`，与 research.json 整体一致。回退时切换对应源码和同版本安装环境。不要对业务库执行逆向迁移。旧研究执行标识仅由原源码和原依赖复核。新标识单独登记。

空白基线上应用 repro.patch，七个失败样例对应 PID 目录、自测命令、影子目标、两种批处理策略、storage 导入副作用及显式配置被跳过。回归用例随各自修复一起纳入常规测试，避免让中间版本依赖尚未完成的阶段。安装验收时确保 `mcp_contract.json` 与 `verify_installed_delivery.py` 同目录；契约不从待验版本重新生成。
