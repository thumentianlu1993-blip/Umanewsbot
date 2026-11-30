# CI 镜像官方源 HTTPS 传输候选

## 证据与因果边界

2026-11-30 UTC 09:53 的 run 46394741872 已成功构建镜像（随后业务测试红）；UTC 12:58、13:03 的 run 46423758671 两次在 APT 下载索引时连接 archive/security.ubuntu.com:80 超时。三次 Dockerfile 相同，基础镜像均为 ubuntu:24.04 / sha256:562111b88caa79c71391c0c4d3c2114a7d5c35915c20561fd893cb1e07929e6b。runner 2.338.2、ubuntu image 20261122.23.1 亦相同；成功在 westus3，第二次失败在 eastus，不能据此直接断言地区策略。

本机宿主同一时点 HTTP/HTTPS 均通；相同 amd64 镜像中 HTTP 下载及 Ubuntu keyring 签名验证成功，直接 HTTPS 因缺 CA 失败，临时挂载现有系统 CA 后 HTTPS 及签名验证成功。这证明安全 HTTPS 需要 CA bootstrap，不证明 GitHub 失败必然是端口策略。远端同 runner 的宿主/容器 HTTP/HTTPS 对照与完整构建复验另存原始收据。

## 变更

仅 deploy/test-impact/Dockerfile 和 scripts/run_test_plan.py 的测试镜像构建：同一 Ubuntu 官方 archive/security/ports 源只把 http 改为 https，发行版、组件、Signed-By keyring、软件包集合不变。基础镜像仍 ubuntu:24.04。不换源、不增加网络许可、不使用未知缓存或镜像。

Ubuntu 最小镜像初始没有 ca-certificates。通过 BuildKit 临时 secret 挂载执行机既有系统公开 CA bundle（Linux /etc/ssl/certs/ca-certificates.crt；macOS /etc/ssl/cert.pem），只用于本次 APT 下载；显式保留 Verify-Peer/Verify-Host=true 和 Ubuntu 软件包签名验证。不读取环境覆盖，不传认证材料，不关闭 TLS/签名检查。包安装后使用镜像自身 Ubuntu ca-certificates，bootstrap bundle 不进入镜像层。构建收据仅保留 bundle SHA 与验证方式，不输出内容。

缺少/损坏 CA 或误含私钥的输入拒绝构建。没有修改测试收集、分片、网络 none、资源限制、必过门禁、跳过清单或生产构建文件。此修改需要 BuildKit 的 secret mount（现有 GitHub Docker build 已使用 BuildKit）。

APT HTTPS 行为参考 Ubuntu 官方说明：https://manpages.ubuntu.com/manpages/bionic/man1/apt-transport-https.1.html 。

## 验证与交付

新增 3 项构建合同测试先 RED 后 GREEN，覆盖 CA 无效拒绝、临时挂载/哈希记录和包/签名/TLS 保护不变；完整工具回归另记。固定候选构建成功不等于业务门禁通过，需 #336 和已独立认可 #337 的联合候选完整未收窄 CI。

诊断收据目录：/Users/mentianlu/.codex/runtime/ci-transport-integration-20261130 。不改 O03 固定树、原 CI 修复工件、生产或长期监控；合并/发布仍按根 AGENTS.md。回退仅撤销此独立 CI 变更，无迁移/配置/数据回滚。
