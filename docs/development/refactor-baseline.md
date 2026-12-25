# 结构重构基线

基准提交为 `20c852e93698aeec09ee1ac2d2abc7c26aad54e7`。在原项目的 `.aiask-local/releases/deep-20c852e/` 留存以下离线复核资料。这些资料不随仓库分发。

| 核对内容 | 证据 |
| --- | --- |
| 旧版本及依赖 | source.tar.gz、commit、wheels/、requirements/、packages.json、SHA256SUMS |
| 研究标识与来源 | research.json，425 个执行文件。复核时使用原环境，禁止覆写旧记录 |
| 目录、依赖与入口 | audit/、metrics.json、script-references.csv、cli.json |
| 根测试及逐包测试 | root-git.log、by-package.log。基线为 4591 通过、23 跳过 |
| 安装交付 | clean2.log、git-installed.json、surface.json、skill-factory.log |
| 运行路径 | route-audit.log、supervisor-preview.log、shadow-probe.log |
| 已复现的失败 | repro.patch 和 red.log，覆盖影子回归、就绪命令、PID 目录及宿主装配 |

根据安装态 stdio 握手后分页枚举的工具清单生成 `scripts/testing/mcp_contract.json`。两个数据服务应使用同一份 144 项契约。另有工厂 6 项、东方财富 8 项、QMT 4 项、通达信 6 项及同花顺 4 项。每项保留完整输入结构。HTTP 比较包含 5 个已退役桌面端路径的响应，合计 175 对方法与路径。

回退时切换对应源码和同版本安装环境。不要对业务库执行逆向迁移。旧研究执行标识仅由原源码和原依赖复核。新标识单独登记。
