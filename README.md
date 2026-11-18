# Topaz Batch for DaVinci Resolve

在 DaVinci Resolve 中调用本机 Topaz Video 的第三方 Windows 批处理脚本面板。

v2.5.2 默认 **Proteus、3840×2160、60 FPS、整个源文件**。保留 1×、2×、4×、其他本机已下载模型及保持源帧率选项。固定 4K 保持显示比例，非 16:9 补黑边。

新增分档标色：源视频短边低于 720P 默认橙色，720P 至低于 1080P 默认紫色。两种颜色可自选。**低于 1080P 追加队列仍包含这两档**，并保留当前颜色。

支持轨道与片段颜色筛选、低清片段标色、队列进度、同源同参数去重、输出到源文件旁，以及在上方新轨道自动回填。已有队列保存自己的参数，升级不会改写旧任务。

需要自行安装和授权 DaVinci Resolve Studio、Topaz Video，并下载所需模型。缺少 Proteus 或补帧模型时面板会提示。项目不包含这两款软件、授权或模型；也不是官方 OFX 插件。

[下载最新 Windows 离线安装包](https://github.com/123ez123/davinci-topaz-batch/releases/latest)。安装及操作见 [安装说明](安装说明.md) 和 [使用说明](使用说明.md)。菜单入口为“工作区 → 脚本 → Utility → Topaz Batch”。

## 验证

本机使用 Proteus 和 Apollo 实际输出 4K60，覆盖 1080P、23.976 fps、竖屏源，另验证旧 2× 模式。独立测试项目覆盖 23.976、25 fps 时间线回填，要求起点和长度精确一致。

混合帧率的源入点使用 Resolve 亚帧时间核验，允许的取整误差至多半个输出帧。v2.5.2 支持整源变速片段补帧后映射回填；已验证 10% / 50% 慢放、23.976 慢放及正向曲线变速。映射结果要求人工检查；不要把本次短样本测试理解为所有素材或硬件兼容性保证。

在 Windows Python 中运行核心回归检查：

```powershell
python -m unittest discover -s tests -v
```

## 构建离线安装包

把独立 Python Windows x64 运行库放在 `vendor/runtime/`，通用 FFmpeg 归档放在 `vendor/ffmpeg-9.0.2-essentials_build.zip`，然后运行 `python build.py`。归档 SHA256 会被核验。运行库需保留 `python314._pth` 中的 `..` 和 `import site`，以加载上层面板模块。应遵循所分发运行库及 FFmpeg 的许可证。

源码库不收录本机路径配置、队列、项目备份、视频、模型权重、日志或二进制安装包。安装包适合单独放入 GitHub Release 资产。
