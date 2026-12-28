# 英语听力课堂

Windows 10/11 x64 上运行的离线听力课件工具。导入录音、试卷和答案解析后，可以逐题播放、展示原文与解题标注，并调整音频切分区间。试卷和答案解析都支持文字版 PDF 和扫描版 PDF。

DongzheJi 发起这个项目，为方便担任高中英语教师的爱人备课和讲解听力试题。作者为 DongzheJi 和 Codex（OpenAI）。

## 最近更新

- 改进了双栏 PDF 的阅读顺序，减少漏题和选项串行。
- 导入时自动核对题号、选项和答案。遇到难以定位的录音，本地语义模型会推荐试听位置。
- 点击「教师后台」可试听、调整起止时间或更改小题归属。待校对的课件会存为草稿，确认后再替换课堂课件。

## 下载 Windows 免安装版

1. [下载完整运行包](https://github.com/DongzheJi/listening-classroom/releases/latest/download/listening-classroom-windows-x64.zip)。学校网络连接 GitHub 不稳定时，可以由一人提前下载，再把同一个 ZIP 通过 U 盘或校内渠道发给老师。
2. 右键 ZIP 选择「全部解压缩」，打开解压后的 `ListeningClassroom` 文件夹。
3. 双击 `Start.bat`。如果 Windows 隐藏了文件后缀，文件名显示为 `Start`，类型为「Windows 批处理文件」。

包内包含 Python、语音识别模型、扫描件 OCR 和音频工具。解压后的整个文件夹也可以复制到另一台 Windows 10/11 x64 电脑，启动和识别可离线完成。

也可以在 Windows PowerShell 中下载到当前目录。

```powershell
Invoke-WebRequest -UseBasicParsing 'https://github.com/DongzheJi/listening-classroom/releases/latest/download/listening-classroom-windows-x64.zip' -OutFile '.\listening-classroom-windows-x64.zip' -ErrorAction Stop
```

## 复制到另一台电脑

完整复制 `ListeningClassroom` 文件夹到目标电脑的可写目录，双击 `Start.bat`。运行环境、模型和当前课件随文件夹携带。新课件成功导入后会替换旧课件。浏览器连不上本机服务时，也可以双击 `打开离线课堂.bat`。从文件模式导入材料，双击 `导入离线课件.bat`。

## 从 GitHub 更新

Git 记录程序源码。运行环境、模型和已导入课件保存在本地。首次获取仓库后，从同版本的 Windows 免安装 ZIP 解压 `ListeningClassroom`，将其中的 `runtime` 和 `vendor` 拷到 Git 检出目录里的 `ListeningClassroom`。之后可在仓库根目录执行 `git pull --ff-only` 更新源码，再运行 `ListeningClassroom/Start.bat`。

学校电脑可直接使用上面的免安装包，无需安装 Git 或 Python。

## 制作 Windows 发布包

在已有运行文件的仓库根目录执行以下命令。

```powershell
.\ListeningClassroom\runtime\python\python.exe -B .\scripts\package_release.py
```

输出位于 `dist`。发布包从空课件库启动。保存在本机的旧版本和原始测试资料位于 `_local`。课件格式和使用方式见 [使用说明](ListeningClassroom/使用说明.md)。

## 许可证

自 v0.4.1 起，项目原创源码与文档采用 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE) 源码可用许可证，对 Anthropic 及条款列明的相关方设有使用限制。此前已发布的版本沿用原许可。随包分发的模型和运行组件适用[各自的许可证](ListeningClassroom/runtime/licenses/第三方组件.md)。
