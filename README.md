# AssetStudioNaraka

永劫无间（NARAKA: BLADEPOINT）资源浏览、索引检索、FBX/JSON 导出与 Blender 材质/近景处理工作台。

## 界面示例

![主界面示例](界面示例/model.png)

## 使用与构建

- 直接使用可在 [Releases](../../releases) 下载打包好的程序，解压后运行 `AssetStudioNaraka.exe`。
- 详细功能说明见 [使用说明.md](使用说明.md)。
- 源码构建环境：Windows x64、Visual Studio 2022 C++、CMake、.NET 8 SDK、PowerShell 7：

```powershell
.\publish-studio.ps1
```

## 开源协议

本项目源码基于 [PolyForm Noncommercial License 1.0.0](LICENSE) 发布，**仅限个人学习、研究与非商业用途，禁止用于任何商业用途**。
第三方组件（如 `ufbx`、`AssetStudio`）保留其各自原许可协议。
