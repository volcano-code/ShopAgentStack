# 发布与分发规范

[文档首页](README.md) · [许可证](../LICENSE) · [来源清单](../THIRD_PARTY_NOTICES.md)

## 许可证与来源

项目原创代码与文档采用 Apache-2.0。上游 mall 的许可证、作者注释和修改说明保留，具体来源见 THIRD_PARTY_NOTICES.md。其他依赖、模型、容器和资源遵循各自许可，根目录 LICENSE 不替代第三方声明。

前端构建资源包含依赖许可证文本。分发镜像、模型权重或其他资源时，应按实际分发内容核对许可；Compose 中的镜像引用与重新打包镜像属于不同的分发范围。

## 交付内容

- 保留源代码、依赖锁文件、部署配置、迁移、合成数据和工程文档。
- 本机凭据、数据库、模型缓存、日志及测试输出不进入仓库。
- 展示素材使用合成业务数据，检查图片中的账号、联系方式与地址。
- 功能介绍与代码保持一致，明确模拟流程、部署边界和第三方来源。

## M6.9 的公开范围

公开源代码保留合成任务、评测程序和技术说明。演示附件使用项目绘制的合成轨迹，包含多个实验场景。客户、客服和管理端截图以[清单](assets/screenshots/manifest.json)为准。本机原始输出、历史复算档案、个人求职资料、训练权重和未核实来源的旧截图均不随版本发布。

下载时对照 [M6.9 版本页](https://github.com/volcano-code/ShopAgentStack/releases/tag/M6.9)的提交号和附件摘要。通过[源码检查与复现步骤](m69-freeze.md)运行本地验证。远端测试以对应提交的 [Shop quality](https://github.com/volcano-code/ShopAgentStack/actions/workflows/shop-quality.yml) 记录为准。

## 发布流程

1. 按安装指南构建并运行应用，检查迁移、数据导入、模型缓存与端口配置。
2. 在隔离环境执行对应回归测试，故障测试结束后恢复服务。
3. 检查跟踪文件及 Git 历史中的凭据、个人信息和第三方材料；发现凭据泄露时撤销或轮换凭据。
4. 核对许可证、依赖与分发资源，配置仓库可见性、默认分支及漏洞报告入口。
5. 发布与源码对应的版本，说明功能变化、兼容性和部署要求。

常用检查入口：

```powershell
git status --short
git ls-files
git log --all --name-only --format=
git remote -v
git check-ignore .env .local/p1-accounts.json .local/agent-encryption.key
```

文件列表检查需结合凭据扫描与素材审查；公开问题中仅提供必要的脱敏输出。共享历史重写需要协调协作者，避免覆盖其他人的提交。
